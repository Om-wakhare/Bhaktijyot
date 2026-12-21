import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Plus, RotateCcw, Trash2 } from 'lucide-react';
import { Select as IconSelect, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Alert, Button, Field, Input, Select, cn } from '../ui';
import { MAX_TYPE_FIELDS, newFieldId, planColumns, sameLayout } from './certificateLayout';

function IconImage({ icon, size = 28 }) {
  if (icon?.image) {
    return <img src={icon.image} alt="" width={size} height={size} className="rounded-full" style={{ width: size, height: size }} />;
  }
  return (
    <span
      aria-hidden="true"
      className="inline-flex items-center justify-center rounded-full bg-primary-dark text-[10px] font-semibold text-ivory"
      style={{ width: size, height: size }}
    >
      {(icon?.name || '?').slice(0, 1)}
    </span>
  );
}

/** Pick one of the template's own icons (shown exactly as printed). */
function IconPicker({ value, onChange, icons, fieldLabel }) {
  const current = icons.find((i) => i.key === value) || icons[0];
  return (
    <IconSelect value={value} onValueChange={onChange}>
      <SelectTrigger
        aria-label={`Icon for ${fieldLabel || 'this field'}: ${current?.name || ''}`}
        className="h-10 w-[62px] shrink-0 gap-1 border-espresso/20 bg-white px-1.5 focus:ring-2 focus:ring-primary"
      >
        <IconImage icon={current} />
      </SelectTrigger>
      <SelectContent className="max-h-72 border-espresso/15 bg-white">
        {icons.map((i) => (
          <SelectItem key={i.key} value={i.key} className="cursor-pointer py-1 text-espresso focus:bg-gold/12">
            <span className="flex items-center gap-2">
              <IconImage icon={i} size={26} />
              {i.name}
            </span>
          </SelectItem>
        ))}
      </SelectContent>
    </IconSelect>
  );
}

const iconButton = 'inline-flex h-9 w-9 items-center justify-center rounded-md text-espresso/70 hover:bg-espresso/5 hover:text-espresso disabled:opacity-30 disabled:hover:bg-transparent focus:outline-none focus-visible:ring-2 focus-visible:ring-primary';

/**
 * What is printed on the certificate: its type (title + the two tags) and its fields.
 * Changes apply to the certificate being made straight away; "Save" stores them in the type.
 */
export function CertificateLayoutEditor({
  types, selectedTypeId, onSelectType, layout, setLayout, savedLayout, library, problems = {},
  busy, onSaveType, onSaveAsNew, onDeleteType,
}) {
  const [notice, setNotice] = useState('');
  const [focusId, setFocusId] = useState('');
  const focusRef = useRef(null);
  useEffect(() => { if (focusId && focusRef.current) focusRef.current.focus(); }, [focusId]);

  const maxFields = library?.max_fields ?? 16;
  const limits = library?.limits ?? { title: 40, tag: 30, label: 40 };
  const icons = library?.icons ?? [];
  const selectedType = types.find((t) => t.id === selectedTypeId);
  const dirty = !sameLayout(layout, savedLayout);

  const fields = layout.fields;
  const enabledCount = fields.filter((f) => f.enabled).length;
  const columns = planColumns(enabledCount);
  // Column of each printed field, in print order
  const placeAt = {};
  let printed = 0;
  fields.forEach((f) => {
    if (!f.enabled) return;
    const inLeft = columns && printed < columns.left;
    placeAt[f.id] = inLeft ? `Left ${printed + 1}` : `Right ${printed - (columns?.left ?? 0) + 1}`;
    printed += 1;
  });

  const update = (patch) => setLayout((l) => ({ ...l, ...patch }));
  const updateField = (id, patch) => setLayout((l) => ({ ...l, fields: l.fields.map((f) => (f.id === id ? { ...f, ...patch } : f)) }));
  const move = (index, delta) => setLayout((l) => {
    const next = [...l.fields];
    const target = index + delta;
    if (target < 0 || target >= next.length) return l;
    [next[index], next[target]] = [next[target], next[index]];
    return { ...l, fields: next };
  });
  const remove = (id) => setLayout((l) => ({ ...l, fields: l.fields.filter((f) => f.id !== id) }));

  const toggle = (f) => {
    if (!f.enabled && enabledCount >= maxFields) {
      setNotice(`At most ${maxFields} fields fit on the certificate. Switch one off first.`);
      return;
    }
    setNotice('');
    updateField(f.id, { enabled: !f.enabled });
  };

  const addField = (def) => {
    if (fields.length >= MAX_TYPE_FIELDS) return;
    const enabled = enabledCount < maxFields;
    setNotice(enabled ? '' : `${maxFields} fields are already printed, so the new one is switched off. Switch another off to print it.`);
    const field = def
      ? { id: def.id, label: def.label, icon: def.icon, enabled }
      : { id: newFieldId(), label: '', icon: 'remark', enabled };
    setLayout((l) => ({ ...l, fields: [...l.fields, field] }));
    if (!def) setFocusId(field.id);
  };

  const missingDefaults = (library?.default_fields ?? []).filter((d) => !fields.some((f) => f.id === d.id));

  return (
    <div className="space-y-5">
      {/* Certificate type */}
      <div>
        <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-espresso/60">Certificate type</p>
        <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Certificate type">
          {types.map((t) => {
            const selected = t.id === selectedTypeId;
            return (
              <button
                key={t.id}
                type="button"
                role="radio"
                aria-checked={selected}
                onClick={() => onSelectType(t.id)}
                className={cn(
                  'min-h-[36px] rounded-lg border px-3 py-1.5 text-sm transition-colors',
                  selected ? 'border-gold bg-gold/12 font-semibold text-gold-800' : 'border-espresso/15 text-espresso hover:border-espresso/30',
                )}
              >
                {t.name}
              </button>
            );
          })}
        </div>
      </div>

      {/* Title and tags */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field
          label="Title at the top"
          htmlFor="cert-title"
          className="sm:col-span-2"
          error={problems.title || undefined}
          hint="Printed in gold, e.g. Natural Gemstone, Natural Rudraksha."
        >
          <Input
            id="cert-title"
            value={layout.name}
            onChange={(e) => update({ name: e.target.value })}
            maxLength={limits.title}
            aria-invalid={problems.title ? 'true' : undefined}
          />
        </Field>
        <Field label="Tag under the name box" htmlFor="cert-name-label" error={problems.name_label || undefined}>
          <Input
            id="cert-name-label"
            value={layout.name_label}
            onChange={(e) => update({ name_label: e.target.value })}
            maxLength={limits.tag}
            aria-invalid={problems.name_label ? 'true' : undefined}
          />
        </Field>
        <Field label="Tag under the photo" htmlFor="cert-photo-label" error={problems.photo_label || undefined}>
          <Input
            id="cert-photo-label"
            value={layout.photo_label}
            onChange={(e) => update({ photo_label: e.target.value })}
            maxLength={limits.tag}
            aria-invalid={problems.photo_label ? 'true' : undefined}
          />
        </Field>
      </div>

      {/* Fields */}
      <div>
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-xs font-semibold uppercase tracking-wide text-espresso/60">Fields on the certificate</p>
          <p className={cn('text-xs', enabledCount > maxFields ? 'font-semibold text-red-700' : 'text-espresso/60')}>
            {enabledCount} of {maxFields} printed
          </p>
        </div>
        {problems.layout && <Alert tone="error" className="mb-2">{problems.layout}</Alert>}
        {notice && <Alert tone="warning" className="mb-2" onDismiss={() => setNotice('')}>{notice}</Alert>}

        {fields.length === 0 ? (
          <p className="rounded-lg border border-dashed border-espresso/20 px-3 py-4 text-center text-sm text-espresso/60">
            No fields. Add one below, or use the default fields.
          </p>
        ) : (
          <ul className="divide-y divide-espresso/10 rounded-lg border border-espresso/15">
            {fields.map((f, i) => {
              const labelProblem = problems[`label:${f.id}`];
              const name = f.label.trim() || 'this field';
              return (
                <li key={f.id} className={cn('px-2 py-2 sm:px-3', !f.enabled && 'bg-ivory/70')}>
                  {/* Phones: name on its own line, the controls under it. Wider: one line. */}
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 sm:flex-nowrap">
                    <input
                      type="checkbox"
                      checked={f.enabled}
                      onChange={() => toggle(f)}
                      aria-label={`Print ${name} on the certificate`}
                      className="h-5 w-5 shrink-0 cursor-pointer accent-primary"
                    />
                    <IconPicker value={f.icon} onChange={(icon) => updateField(f.id, { icon })} icons={icons} fieldLabel={f.label} />
                    <Input
                      ref={focusId === f.id ? focusRef : undefined}
                      value={f.label}
                      onChange={(e) => updateField(f.id, { label: e.target.value })}
                      placeholder="Field name, e.g. Mukhi"
                      maxLength={limits.label}
                      aria-label={`Name of field ${i + 1}`}
                      aria-invalid={labelProblem ? 'true' : undefined}
                      className={cn('min-w-0 shrink grow basis-32 sm:basis-0', !f.enabled && 'text-espresso/55', labelProblem && 'border-red-400 focus:ring-red-300')}
                    />
                    <div className="ml-auto flex shrink-0 items-center">
                      <span className="mr-1 w-14 text-right text-[11px] text-espresso/55">
                        {f.enabled ? placeAt[f.id] : 'Off'}
                      </span>
                      <button type="button" className={iconButton} onClick={() => move(i, -1)} disabled={i === 0} aria-label={`Move ${name} up`}>
                        <ChevronUp className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <button type="button" className={iconButton} onClick={() => move(i, 1)} disabled={i === fields.length - 1} aria-label={`Move ${name} down`}>
                        <ChevronDown className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <button type="button" className={cn(iconButton, 'hover:text-red-700')} onClick={() => remove(f.id)} aria-label={`Remove ${name}`}>
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    </div>
                  </div>
                  {labelProblem && <p className="mt-1 pl-7 text-[11px] text-red-700">{labelProblem}</p>}
                </li>
              );
            })}
          </ul>
        )}

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => addField(null)} disabled={fields.length >= MAX_TYPE_FIELDS}>
            <Plus className="h-4 w-4" aria-hidden="true" /> Add a field
          </Button>
          {missingDefaults.length > 0 && (
            <Select
              aria-label="Add one of the default fields"
              value=""
              onChange={(e) => {
                const def = missingDefaults.find((d) => d.id === e.target.value);
                if (def) addField(def);
              }}
              className="w-auto py-1.5 text-xs"
              disabled={fields.length >= MAX_TYPE_FIELDS}
            >
              <option value="">Add a default field…</option>
              {missingDefaults.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}
            </Select>
          )}
        </div>
        <p className="mt-2 text-[11px] text-espresso/60">
          Ticked fields are printed in this order: down the left column, then the right. With more than 14 they sit a little closer together.
        </p>
      </div>

      {/* Saving the type */}
      <div className="flex flex-wrap items-center gap-2 border-t border-espresso/10 pt-4">
        <Button size="sm" onClick={onSaveType} disabled={!dirty || busy || !selectedType}>
          {busy === 'save' ? 'Saving…' : `Save to “${selectedType?.name ?? 'type'}”`}
        </Button>
        <Button size="sm" variant="outline" onClick={onSaveAsNew} disabled={!!busy}>
          Save as a new type…
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setLayout(savedLayout)} disabled={!dirty || !!busy}>
          <RotateCcw className="h-4 w-4" aria-hidden="true" /> Undo changes
        </Button>
        <Button size="sm" variant="ghost" onClick={onDeleteType} disabled={!!busy || types.length <= 1} className="text-red-700 hover:text-red-800">
          Delete type
        </Button>
        {dirty && <span className="text-[11px] text-espresso/60">Changes apply to this certificate now. Save them to use them next time too.</span>}
      </div>
    </div>
  );
}
