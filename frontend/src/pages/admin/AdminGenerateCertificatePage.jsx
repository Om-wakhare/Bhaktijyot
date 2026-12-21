import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import api, { getErrorMessage } from '../../services/apiClient';
import { mediaUrl } from '../../services/media';
import {
  Alert, Button, Card, Field, FileInput, Input, Page, Textarea, cn,
} from '../../components/admin/ui';
import { useToast } from '../../components/admin/Toast';
import { useConfirm } from '../../components/admin/ConfirmDialog';
import { fileExt, formatBytes, formatDateTime } from '../../components/admin/adminUtils';
import { CertificateLayoutEditor } from '../../components/admin/certificates/CertificateLayoutEditor';
import { NewTypeDialog } from '../../components/admin/certificates/NewTypeDialog';
import {
  PLACEHOLDERS, certificateData, layoutFromType, layoutPayload, sameLayout,
} from '../../components/admin/certificates/certificateLayout';

// MIME types + extensions: Android file pickers filter on MIME type, desktop browsers on extension.
const IMAGE_ACCEPT = 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp';
const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'webp'];
const MAX_TEMPLATE_BYTES = 15 * 1024 * 1024;
const MAX_PHOTO_BYTES = 8 * 1024 * 1024;
const MAX_VALUE_CHARS = 200; // server ceiling; whether it fits is decided by the live preview
const MULTIPART = { headers: { 'Content-Type': 'multipart/form-data' } };

/* The template's own 14 fields: used when a template's fields can't be changed. */
const TEMPLATE_FIELDS = [
  ['colour', 'Color'], ['shape', 'Shape'], ['transparency', 'Transparency'], ['hardness', 'Hardness'],
  ['magnification', 'Magnification'], ['treatment', 'Treatment'], ['remark', 'Remark'], ['on_behalf', 'On Behalf'],
  ['weight', 'Weight'], ['cut', 'Cut'], ['ri', 'Refractive Index (RI)'], ['specific_gravity', 'Specific Gravity'],
  ['observation', 'Observation'], ['origin', 'Origin'],
].map(([id, label]) => ({ id, label, enabled: true }));

const today = () => new Date().toLocaleDateString('en-CA'); // YYYY-MM-DD in local time

const emptyBase = () => ({ certificate_no: '', issue_date: today(), stone_name: '' });
const emptyExtras = () => ({ size: '', report_for: '' }); // old landscape template only

/** "NAME OF THE RUDRAKSHA" / "name of the rudraksha" → "Name of the rudraksha" for form labels. */
function sentenceCase(text, fallback) {
  const t = String(text || '').replace(/\s+/g, ' ').trim();
  if (!t) return fallback;
  return t.charAt(0).toUpperCase() + t.slice(1).toLowerCase();
}

function pdfUrl(pngPath) {
  if (!pngPath || !/\.png$/i.test(pngPath)) return '';
  return mediaUrl(pngPath.replace(/\.png$/i, '.pdf'));
}

/** Mirrors the server: template name = file stem with anything but letters/digits/space/-/_ turned into "-". */
function templateNameFromFile(filename) {
  const stem = String(filename || '').replace(/\.[^.]*$/, '');
  return stem
    .trim()
    .replace(/[^A-Za-z0-9 _-]+/g, '-')
    .replace(/^[ _-]+|[ _-]+$/g, '')
    .slice(0, 80);
}

function imageFileError(file, maxBytes, what) {
  if (!file) return '';
  if (!IMAGE_EXTS.includes(fileExt(file.name))) return `${what} must be a PNG, JPG or WebP image.`;
  if (file.size > maxBytes) return `${what} is too large (${formatBytes(file.size)}; max ${maxBytes / (1024 * 1024)} MB).`;
  return '';
}

/** Small JPEG of the gemstone photo, so the live preview stays quick. */
async function smallPhoto(file) {
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const scale = Math.min(1, 320 / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bmp.width * scale);
    canvas.height = Math.round(bmp.height * scale);
    canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
    bmp.close?.();
    return await new Promise((resolve) => canvas.toBlob((b) => resolve(b || file), 'image/jpeg', 0.85));
  } catch {
    return file;
  }
}

const PROBLEM = new Set(['too_long', 'unprintable', 'invalid', 'duplicate']);
const PREVIEW_DELAY_MS = 250; // wait this long after the last keystroke

/** The preview's fit report arrives base64-encoded (UTF-8 JSON) in a response header. */
function readFitHeader(value) {
  if (!value) return { fields: {}, problems: {} };
  const bytes = Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
  return JSON.parse(new TextDecoder().decode(bytes));
}

/** Error bodies come back as a Blob when we asked for an image: turn them into JSON again. */
async function previewError(err) {
  const body = err?.response?.data;
  if (body instanceof Blob) {
    try { err.response.data = JSON.parse(await body.text()); } catch { /* keep generic message */ }
  }
  return getErrorMessage(err, 'Could not update the preview.');
}

export function AdminGenerateCertificatePage() {
  const toast = useToast();
  const confirm = useConfirm();

  // ── Template management ──────────────────────────────────────────────────
  const [templates, setTemplates] = useState([]);
  const [templatesLoading, setTemplatesLoading] = useState(true);
  const [templatesError, setTemplatesError] = useState('');
  const [selectedTemplate, setSelectedTemplate] = useState('');
  const [templateFile, setTemplateFile] = useState(null);
  const [templateInputKey, setTemplateInputKey] = useState(0);
  const [uploadingTemplate, setUploadingTemplate] = useState(false);
  const [templateMsg, setTemplateMsg] = useState(null); // { tone, text }
  const [deletingTemplate, setDeletingTemplate] = useState('');

  const fetchTemplates = useCallback(async () => {
    setTemplatesLoading(true);
    setTemplatesError('');
    try {
      const res = await api.get('/certificates/templates');
      const list = Array.isArray(res.data) ? res.data : [];
      setTemplates(list);
      // Keep the current choice if it still exists, otherwise pick the first template
      setSelectedTemplate((prev) => (prev && list.some((t) => t.name === prev) ? prev : list[0]?.name ?? ''));
      return list;
    } catch (err) {
      setTemplatesError(getErrorMessage(err, 'Could not load certificate templates.'));
      return null;
    } finally {
      setTemplatesLoading(false);
    }
  }, []);

  useEffect(() => { fetchTemplates(); }, [fetchTemplates]);

  const onTemplateFileChange = (e) => {
    const file = e.target.files?.[0] ?? null;
    setTemplateMsg(null);
    const err = imageFileError(file, MAX_TEMPLATE_BYTES, 'Template');
    if (err) {
      setTemplateMsg({ tone: 'error', text: err });
      setTemplateFile(null);
      setTemplateInputKey((k) => k + 1);
      return;
    }
    if (file && !templateNameFromFile(file.name)) {
      setTemplateMsg({ tone: 'error', text: 'Rename the file using letters, numbers, spaces, hyphens or underscores.' });
      setTemplateFile(null);
      setTemplateInputKey((k) => k + 1);
      return;
    }
    setTemplateFile(file);
  };

  const handleUploadTemplate = async (e) => {
    e.preventDefault();
    if (!templateFile || uploadingTemplate) return;
    setTemplateMsg(null);
    setUploadingTemplate(true);
    try {
      // Uploading a template with an existing name replaces it on the server — ask first
      const name = templateNameFromFile(templateFile.name);
      const latest = (await fetchTemplates()) ?? templates;
      if (latest.some((t) => t.name === name)) {
        const ok = await confirm({
          title: `Replace template “${name}”?`,
          message: 'A template with this name already exists. Uploading will overwrite it for all future certificates (existing certificates are not changed).',
          confirmLabel: 'Replace template',
          tone: 'danger',
        });
        if (!ok) return;
      }

      const fd = new FormData();
      fd.append('file', templateFile);
      const res = await api.post('/certificates/templates', fd, MULTIPART);
      const savedName = res.data?.name || name;
      setTemplateMsg({ tone: 'success', text: `Template “${savedName}” uploaded.` });
      setTemplateFile(null);
      setTemplateInputKey((k) => k + 1);
      await fetchTemplates();
      setSelectedTemplate(savedName);
    } catch (err) {
      setTemplateMsg({ tone: 'error', text: getErrorMessage(err, 'Template upload failed.') });
    } finally {
      setUploadingTemplate(false);
    }
  };

  const handleDeleteTemplate = async (name) => {
    const ok = await confirm({
      title: `Delete template “${name}”?`,
      message: 'Certificates already generated with it are not affected.',
      confirmLabel: 'Delete template',
      tone: 'danger',
    });
    if (!ok) return;
    setDeletingTemplate(name);
    try {
      await api.delete(`/certificates/templates/${encodeURIComponent(name)}`);
      toast.success(`Template “${name}” deleted`);
      if (selectedTemplate === name) setSelectedTemplate('');
      await fetchTemplates();
    } catch (err) {
      toast.error(getErrorMessage(err, 'Could not delete the template.'));
    } finally {
      setDeletingTemplate('');
    }
  };

  // ── Certificate type: title, tags and fields ─────────────────────────────
  const [types, setTypes] = useState([]);
  const [typesLoading, setTypesLoading] = useState(true);
  const [typesError, setTypesError] = useState('');
  const [selectedTypeId, setSelectedTypeId] = useState(null);
  const [layout, setLayout] = useState(null);          // working copy (applies to this certificate)
  const [typeBusy, setTypeBusy] = useState('');        // 'save' | 'create' | 'delete'
  const [newTypeOpen, setNewTypeOpen] = useState(false);
  const [newTypeError, setNewTypeError] = useState('');

  const selectedType = types.find((t) => t.id === selectedTypeId) || null;
  const savedLayout = useMemo(() => layoutFromType(selectedType), [selectedType]);

  const fetchTypes = useCallback(async () => {
    setTypesLoading(true);
    setTypesError('');
    try {
      const res = await api.get('/certificates/types');
      const list = Array.isArray(res.data) ? res.data : [];
      // Runs on page load (and on retry): start with the first type
      setTypes(list);
      setSelectedTypeId(list[0]?.id ?? null);
      setLayout(layoutFromType(list[0]));
    } catch (err) {
      setTypesError(getErrorMessage(err, 'Could not load the certificate types.'));
    } finally {
      setTypesLoading(false);
    }
  }, []);

  useEffect(() => { fetchTypes(); }, [fetchTypes]);

  // Icons (cut from the chosen template), default fields and limits
  const [library, setLibrary] = useState(null);
  const [libraryError, setLibraryError] = useState('');
  const [libraryLoading, setLibraryLoading] = useState(false);
  const fetchLibrary = useCallback(async (templateName) => {
    if (!templateName) { setLibrary(null); return; }
    setLibraryLoading(true);
    setLibraryError('');
    try {
      const res = await api.get('/certificates/field-library', { params: { template_name: templateName } });
      setLibrary(res.data);
    } catch (err) {
      setLibrary(null);
      setLibraryError(getErrorMessage(err, 'Could not load the field icons.'));
    } finally {
      setLibraryLoading(false);
    }
  }, []);
  useEffect(() => { fetchLibrary(selectedTemplate); }, [selectedTemplate, fetchLibrary]);

  const customLayout = !!library?.supported && !!layout;
  const layoutDirty = !!layout && !sameLayout(layout, savedLayout);

  const selectType = async (id) => {
    if (id === selectedTypeId) return;
    const next = types.find((t) => t.id === id);
    if (layoutDirty) {
      const ok = await confirm({
        title: `Switch to “${next?.name}”?`,
        message: `Your unsaved changes to “${selectedType?.name}” (title, tags or fields) will be lost. Values you typed stay.`,
        confirmLabel: 'Switch type',
      });
      if (!ok) return;
    }
    setSelectedTypeId(id);
    setLayout(layoutFromType(next));
  };

  const saveType = async () => {
    if (!selectedType || !layout) return;
    setTypeBusy('save');
    try {
      const res = await api.put(`/certificates/types/${selectedType.id}`, layoutPayload(layout));
      setTypes((list) => list.map((t) => (t.id === res.data.id ? res.data : t)));
      setLayout(layoutFromType(res.data));
      toast.success(`Saved “${res.data.name}”`);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Could not save the certificate type.'));
    } finally {
      setTypeBusy('');
    }
  };

  const createType = async (name) => {
    if (!layout) return;
    setTypeBusy('create');
    setNewTypeError('');
    try {
      const res = await api.post('/certificates/types', { ...layoutPayload(layout), name });
      setTypes((list) => [...list, res.data]);
      setSelectedTypeId(res.data.id);
      setLayout(layoutFromType(res.data));
      setNewTypeOpen(false);
      toast.success(`New type “${res.data.name}” saved`);
    } catch (err) {
      setNewTypeError(getErrorMessage(err, 'Could not save the new type.'));
    } finally {
      setTypeBusy('');
    }
  };

  const deleteType = async () => {
    if (!selectedType) return;
    const ok = await confirm({
      title: `Delete type “${selectedType.name}”?`,
      message: 'Certificates already issued with it keep their title and fields.',
      confirmLabel: 'Delete type',
      tone: 'danger',
    });
    if (!ok) return;
    setTypeBusy('delete');
    try {
      await api.delete(`/certificates/types/${selectedType.id}`);
      const rest = types.filter((t) => t.id !== selectedType.id);
      setTypes(rest);
      setSelectedTypeId(rest[0]?.id ?? null);
      setLayout(layoutFromType(rest[0]));
      toast.success(`Type “${selectedType.name}” deleted`);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Could not delete the type.'));
    } finally {
      setTypeBusy('');
    }
  };

  // ── Certificate details ──────────────────────────────────────────────────
  const [productFile, setProductFile] = useState(null);
  const [previewPhoto, setPreviewPhoto] = useState(null);
  const [productInputKey, setProductInputKey] = useState(0);
  const [productError, setProductError] = useState('');
  const [base, setBase] = useState(emptyBase);       // number, date, name
  const [values, setValues] = useState({});          // field id → value
  const [extras, setExtras] = useState(emptyExtras); // old landscape template only
  const [freeText, setFreeText] = useState('');
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [serverProblems, setServerProblems] = useState({}); // from a refused generate

  const setBaseField = (k) => (e) => setBase((b) => ({ ...b, [k]: e.target.value }));
  const setValue = (id) => (e) => {
    const v = e.target.value;
    setValues((vals) => ({ ...vals, [id]: v }));
  };

  // Fields asked for in the form: the type's ticked fields, or the template's own 14
  const formFields = customLayout ? layout.fields.filter((f) => f.enabled) : TEMPLATE_FIELDS;
  const nameLabel = customLayout ? sentenceCase(layout.name_label, 'Name of the stone') : 'Name of the stone';
  const photoLabel = customLayout ? sentenceCase(layout.photo_label, 'Gemstone image') : 'Gemstone photo';

  const onProductFileChange = async (e) => {
    const file = e.target.files?.[0] ?? null;
    const err = imageFileError(file, MAX_PHOTO_BYTES, 'Photo');
    setProductError(err);
    if (err) {
      setProductFile(null);
      setPreviewPhoto(null);
      setProductInputKey((k) => k + 1);
      return;
    }
    setProductFile(file);
    setPreviewPhoto(file ? await smallPhoto(file) : null);
  };

  // ── Live preview: exactly what will be printed ───────────────────────────
  // At most one request in flight; while it runs, keystrokes only mark the preview as
  // out of date, and as soon as it returns the newest details are sent. The server
  // never works through a queue of old versions.
  const [preview, setPreview] = useState(null);   // { url, fields, problems }
  const [previewing, setPreviewing] = useState(false);
  const [previewError, setPreviewErrorMsg] = useState('');
  const data = useMemo(
    () => certificateData({ base, values, layout, typeId: selectedTypeId, customLayout, extras }),
    [base, values, layout, selectedTypeId, customLayout, extras],
  );
  // The preview waits until it knows which fields the template takes
  const ready = !!selectedTemplate && !!library && !libraryLoading && (!library.supported || !!layout);
  const latestRef = useRef({});
  latestRef.current = { data, selectedTemplate, previewPhoto };
  const inFlightRef = useRef(false);
  const staleRef = useRef(false);
  const urlRef = useRef('');

  useEffect(() => () => { if (urlRef.current) URL.revokeObjectURL(urlRef.current); }, []);
  useEffect(() => { setServerProblems({}); }, [data]);

  const runPreview = useCallback(async () => {
    if (inFlightRef.current) { staleRef.current = true; return; }
    const { data: d, selectedTemplate: tpl, previewPhoto: photo } = latestRef.current;
    if (!tpl) return;
    inFlightRef.current = true;
    staleRef.current = false;
    try {
      const fd = new FormData();
      fd.append('template_name', tpl);
      fd.append('certificate_data', JSON.stringify(d));
      if (photo) fd.append('product_image', photo, 'preview.jpg');
      const res = await api.post('/certificates/preview', fd, { ...MULTIPART, responseType: 'blob' });
      const fit = readFitHeader(res.headers?.['x-certificate-fit']);
      const url = URL.createObjectURL(res.data);
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = url;
      setPreview({ url, fields: fit.fields || {}, problems: fit.problems || {} });
      setPreviewErrorMsg('');
    } catch (err) {
      setPreviewErrorMsg(await previewError(err));
    } finally {
      inFlightRef.current = false;
      if (staleRef.current) runPreview();   // details changed meanwhile: show the newest
      else setPreviewing(false);
    }
  }, []);

  useEffect(() => {
    if (!ready || result) return undefined;
    setPreviewing(true);
    const timer = window.setTimeout(runPreview, PREVIEW_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [data, ready, previewPhoto, result, runPreview]);

  // Problems by key: field ids (values), 'label:<id>' (field names), title, name_label,
  // photo_label, layout, and the number / date / name. Any problem blocks issuing.
  const problems = useMemo(() => ({ ...(preview?.problems || {}), ...serverProblems }), [preview, serverProblems]);
  const fieldStatus = (key) => preview?.fields?.[key];
  const problemFor = (key) => problems[key] || (PROBLEM.has(fieldStatus(key)?.status) ? fieldStatus(key).message : '');
  const problemCount = Object.keys(problems).length;
  const blocked = problemCount > 0 || !!libraryError;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (saving) return;
    if (!selectedTemplate) { setError('Select a certificate template first.'); return; }
    if (blocked) { setError('Some details won’t print properly yet. Please fix the parts marked in red.'); return; }
    setSaving(true);
    setError('');
    try {
      const formData = new FormData();
      formData.append('template_name', selectedTemplate);
      if (productFile) formData.append('product_image', productFile);
      if (Object.keys(data).length > 0) formData.append('certificate_data', JSON.stringify(data));
      if (freeText.trim()) formData.append('free_text', freeText.trim());
      const res = await api.post('/certificates', formData, MULTIPART);
      setResult({ ...res.data, template: selectedTemplate });
      toast.success(`Certificate ${res.data?.certificate_data?.certificate_no || res.data?.certificate_code || ''} generated`);
    } catch (err) {
      const fieldProblems = err?.response?.data?.fields;
      if (fieldProblems && typeof fieldProblems === 'object') setServerProblems(fieldProblems);
      setError(getErrorMessage(err, 'Failed to generate the certificate. Check the fields and try again.'));
    } finally {
      setSaving(false);
    }
  };

  const startAnother = () => {
    setResult(null);
    setBase(emptyBase());
    setValues({});
    setExtras(emptyExtras());
    setFreeText('');
    setProductFile(null);
    setPreviewPhoto(null);
    setProductInputKey((k) => k + 1);
    setServerProblems({});
    setError('');
  };

  const resultPdf = result ? pdfUrl(result.generated_image_path) : '';
  const printedNumber = result?.certificate_data?.certificate_no || result?.certificate_code;

  const valueField = (f) => {
    const st = fieldStatus(f.id);
    const problem = problemFor(f.id);
    const note = !problem && (st?.status === 'shrunk' || st?.status === 'wrapped') ? st.message : '';
    const label = f.label.trim() || 'Unnamed field';
    return (
      <Field key={f.id} label={label} htmlFor={`cert-v-${f.id}`} error={problem || undefined} hint={note || undefined}>
        <Input
          id={`cert-v-${f.id}`}
          value={values[f.id] ?? ''}
          onChange={setValue(f.id)}
          placeholder={PLACEHOLDERS[f.id]}
          maxLength={MAX_VALUE_CHARS}
          aria-invalid={problem ? 'true' : undefined}
          className={problem ? 'border-red-400 focus:ring-red-300' : undefined}
        />
      </Field>
    );
  };

  const baseField = (key, label, props = {}, hint) => {
    const st = fieldStatus(key);
    const problem = problemFor(key);
    const note = !problem && (st?.status === 'shrunk' || st?.status === 'wrapped') ? st.message : '';
    return (
      <Field label={label} htmlFor={`cert-${key}`} error={problem || undefined} hint={note || hint} className={props.wide ? 'sm:col-span-2' : undefined}>
        <Input
          id={`cert-${key}`}
          name={key}
          type={props.type || 'text'}
          value={base[key]}
          onChange={setBaseField(key)}
          placeholder={props.placeholder}
          maxLength={MAX_VALUE_CHARS}
          aria-invalid={problem ? 'true' : undefined}
          className={problem ? 'border-red-400 focus:ring-red-300' : undefined}
        />
      </Field>
    );
  };

  return (
    <Page title="Generate Certificate" description="Create a new gemstone identification certificate.">
      <div className="space-y-6">

        {/* ── Template management ─────────────────────────────────────── */}
        <Card title="Certificate Templates" subtitle="Upload named template images once, then reuse them from the list below.">
          <div className="space-y-4">
            <form onSubmit={handleUploadTemplate} className="flex flex-wrap gap-3 items-end">
              <Field
                label="Upload new template"
                htmlFor="cert-template-file"
                hint="PNG, JPG or WebP · max 15 MB. The file name becomes the template name, e.g. gemstone-portrait.png"
                className="min-w-[240px] flex-1"
              >
                <FileInput
                  id="cert-template-file"
                  key={templateInputKey}
                  accept={IMAGE_ACCEPT}
                  onChange={onTemplateFileChange}
                  disabled={uploadingTemplate}
                />
              </Field>
              <Button type="submit" disabled={!templateFile || uploadingTemplate} variant="outline">
                {uploadingTemplate ? 'Uploading…' : 'Upload template'}
              </Button>
            </form>

            {templateMsg && (
              <Alert tone={templateMsg.tone} onDismiss={() => setTemplateMsg(null)}>
                {templateMsg.text}
              </Alert>
            )}

            {templatesError ? (
              <Alert
                tone="error"
                action={<Button size="sm" variant="outline" onClick={fetchTemplates}>Retry</Button>}
              >
                {templatesError}
              </Alert>
            ) : templatesLoading && !templates.length ? (
              <p className="text-xs text-espresso/60">Loading templates…</p>
            ) : templates.length > 0 ? (
              <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Certificate template">
                {templates.map((t) => {
                  const selected = selectedTemplate === t.name;
                  return (
                    <div
                      key={t.name}
                      className={cn(
                        'flex items-center rounded-lg border text-sm transition-colors',
                        selected
                          ? 'border-gold bg-gold/12 font-semibold text-gold-800'
                          : 'border-espresso/15 text-espresso hover:border-espresso/30',
                      )}
                    >
                      <button
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        onClick={() => setSelectedTemplate(t.name)}
                        className="min-h-[36px] pl-3 pr-2 py-1.5"
                      >
                        {t.name}
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDeleteTemplate(t.name)}
                        disabled={deletingTemplate === t.name}
                        aria-label={`Delete template ${t.name}`}
                        className="min-h-[36px] min-w-[32px] pr-3 pl-1 py-1.5 text-red-700 hover:text-red-800 text-xs leading-none disabled:opacity-40"
                      >
                        ✕
                      </button>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-espresso/60">No templates yet — upload one above.</p>
            )}
          </div>
        </Card>

        {/* ── What's printed + details + live preview ──────────────────── */}
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2 items-start">
          <div className="min-w-0 space-y-6">
            {!result && (
              <Card
                title="What’s printed on the certificate"
                subtitle="Choose the type, then tick, rename, reorder, add or remove fields. The preview shows the result."
              >
                {!selectedTemplate ? (
                  <p className="text-sm text-espresso/60">Select a template above first.</p>
                ) : libraryError ? (
                  <Alert
                    tone="error"
                    action={<Button size="sm" variant="outline" onClick={() => fetchLibrary(selectedTemplate)}>Retry</Button>}
                  >
                    {libraryError}
                  </Alert>
                ) : !library || libraryLoading ? (
                  <p className="text-xs text-espresso/60">Loading…</p>
                ) : !library.supported ? (
                  <Alert tone="info">
                    The template “{selectedTemplate}” has a fixed title and fields, so they can’t be changed here.
                    Choose the standard BhaktiJyot template to pick your own.
                  </Alert>
                ) : typesError ? (
                  <Alert tone="error" action={<Button size="sm" variant="outline" onClick={fetchTypes}>Retry</Button>}>
                    {typesError}
                  </Alert>
                ) : typesLoading || !layout ? (
                  <p className="text-xs text-espresso/60">Loading certificate types…</p>
                ) : (
                  <CertificateLayoutEditor
                    types={types}
                    selectedTypeId={selectedTypeId}
                    onSelectType={selectType}
                    layout={layout}
                    setLayout={setLayout}
                    savedLayout={savedLayout}
                    library={library}
                    problems={problems}
                    busy={typeBusy}
                    onSaveType={saveType}
                    onSaveAsNew={() => { setNewTypeError(''); setNewTypeOpen(true); }}
                    onDeleteType={deleteType}
                  />
                )}
              </Card>
            )}

            <Card
              title="Certificate Details"
              subtitle={selectedTemplate ? 'The preview updates as you type.' : 'Select a template above first.'}
            >
              {result ? (
                <div className="space-y-3 text-sm text-espresso/80">
                  <p>
                    Certificate <strong>{printedNumber}</strong> was issued. Customers can verify it at the
                    <strong> Verify Certificate</strong> page with this number.
                  </p>
                  <div className="flex flex-wrap gap-2">
                    <Button onClick={startAnother}>Make another certificate</Button>
                    <Button variant="outline" to="/admin/certificates">View all</Button>
                  </div>
                </div>
              ) : (
                <form onSubmit={handleSubmit} className="space-y-4" noValidate>
                  <Field
                    label={`${photoLabel} (optional)`}
                    htmlFor="cert-photo"
                    hint="Fills the photo frame (centre of the photo is kept). PNG, JPG or WebP · max 8 MB."
                    error={productError || undefined}
                  >
                    <FileInput id="cert-photo" key={productInputKey} accept={IMAGE_ACCEPT} onChange={onProductFileChange} />
                  </Field>

                  <div>
                    <p className="text-xs font-semibold text-espresso/60 uppercase tracking-wide mb-2">Identification</p>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      {baseField('certificate_no', 'Certificate No', { placeholder: 'e.g. BJ-2026-001' },
                        'Leave empty for an automatic number. Customers can verify with either.')}
                      {baseField('issue_date', 'Date of issue', { type: 'date' })}
                      {baseField('stone_name', nameLabel, { wide: true, placeholder: customLayout && /rudraksh/i.test(layout.name) ? 'e.g. 5 Mukhi Rudraksha' : 'e.g. Yellow Sapphire (Pukhraj)' })}
                    </div>
                  </div>

                  <div>
                    <p className="text-xs font-semibold text-espresso/60 uppercase tracking-wide mb-2">
                      {customLayout ? `${layout.name.trim() || 'Certificate'} details` : 'Details'}
                    </p>
                    {formFields.length > 0 ? (
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">{formFields.map(valueField)}</div>
                    ) : (
                      <p className="text-sm text-espresso/60">No fields are ticked. Tick some in “What’s printed on the certificate”.</p>
                    )}
                  </div>

                  {/* Old landscape template only */}
                  {!customLayout && (
                    <details className="text-xs text-espresso/60">
                      <summary className="cursor-pointer font-semibold uppercase tracking-wide text-espresso/60 mb-2">Old landscape template only ▸</summary>
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 mt-2">
                        <Field label="Size" htmlFor="cert-size">
                          <Input id="cert-size" name="size" value={extras.size} onChange={(e) => setExtras((x) => ({ ...x, size: e.target.value }))} placeholder="e.g. 8.2 × 6.1 mm" maxLength={MAX_VALUE_CHARS} />
                        </Field>
                        <Field label="Report For" htmlFor="cert-report_for">
                          <Input id="cert-report_for" name="report_for" value={extras.report_for} onChange={(e) => setExtras((x) => ({ ...x, report_for: e.target.value }))} placeholder="Customer name" maxLength={MAX_VALUE_CHARS} />
                        </Field>
                      </div>
                      <Field label="Free text" htmlFor="cert-free-text" hint="Extra notes on the landscape template." className="mt-3">
                        <Textarea id="cert-free-text" rows={2} value={freeText} onChange={(e) => setFreeText(e.target.value)} placeholder="Additional notes..." />
                      </Field>
                    </details>
                  )}

                  {problemCount > 0 && (
                    <Alert tone="error">
                      {problemCount === 1 ? 'One thing doesn’t' : `${problemCount} things don’t`} print properly yet.
                      Fix the parts marked in red{customLayout ? ' (the title, tags and field names are in “What’s printed on the certificate”)' : ''} to continue.
                    </Alert>
                  )}
                  {error && problemCount === 0 && <Alert tone="error">{error}</Alert>}

                  <div className="flex gap-2">
                    <Button type="submit" disabled={saving || !selectedTemplate || blocked || !ready} className="flex-1">
                      {saving ? 'Generating…' : 'Generate Certificate'}
                    </Button>
                    <Button variant="outline" to="/admin/certificates">
                      View all
                    </Button>
                  </div>
                </form>
              )}
            </Card>
          </div>

          <Card
            className="lg:sticky lg:top-6"
            title={result ? 'Issued certificate' : 'Live preview'}
            subtitle={result ? `Created ${formatDateTime(result.created_at)}` : 'Exactly what will be printed (A4).'}
          >
            {result ? (
              <div className="space-y-3">
                <img
                  src={mediaUrl(result.generated_image_path)}
                  alt={`Certificate ${printedNumber}`}
                  className="border border-espresso/10 rounded-xl w-full object-contain"
                />
                <div className="flex flex-wrap items-center gap-3">
                  {resultPdf && (
                    <a
                      href={resultPdf}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-gold/12 border border-gold/40 text-gold-800 text-xs font-semibold hover:bg-gold/20 transition-colors"
                    >
                      Open PDF (A4 print-ready)
                    </a>
                  )}
                  <a
                    href={mediaUrl(result.generated_image_path)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-xs text-espresso/70 font-medium hover:underline"
                  >
                    Open PNG
                  </a>
                </div>
                <p className="text-[11px] text-espresso/60">Opens in a new tab — save or print it from there.</p>
              </div>
            ) : !selectedTemplate ? (
              <div className="text-sm text-espresso/60 py-8 text-center">Select a template to see the preview.</div>
            ) : (
              <div className="space-y-2">
                <div className="relative">
                  {preview?.url ? (
                    <img
                      src={preview.url}
                      alt="Live preview of the certificate"
                      className={cn('border border-espresso/10 rounded-xl w-full object-contain transition-opacity', previewing && 'opacity-70')}
                    />
                  ) : (
                    <div className="aspect-[1/1.414] w-full rounded-xl shimmer-bg" aria-hidden="true" />
                  )}
                  {previewing && (
                    <span role="status" className="absolute right-2 top-2 rounded-full bg-white/90 px-2.5 py-1 text-[11px] font-semibold text-espresso shadow-sm">
                      Updating…
                    </span>
                  )}
                </div>
                {previewError && <Alert tone="warning">{previewError}</Alert>}
                {!previewError && preview && problemCount === 0 && (
                  <p className="text-[11px] text-espresso/60">Everything fits. Text that was too wide was printed a little smaller or on two lines.</p>
                )}
              </div>
            )}
          </Card>
        </div>

        <NewTypeDialog
          open={newTypeOpen}
          initialName={layout && !types.some((t) => t.name.toLowerCase() === layout.name.trim().toLowerCase()) ? layout.name.trim() : ''}
          maxChars={library?.limits?.title ?? 40}
          saving={typeBusy === 'create'}
          error={newTypeError}
          onSave={createType}
          onClose={() => setNewTypeOpen(false)}
        />

      </div>
    </Page>
  );
}
