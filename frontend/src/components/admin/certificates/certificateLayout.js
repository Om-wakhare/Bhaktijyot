/* What a certificate shows: its type (title + tags) and its list of fields.
   Mirrors the server (backend/app/services/certificate_renderer.py); the server always has
   the final say through the live preview's fit report. */

export const MAX_TYPE_FIELDS = 30; // fields a type may list, switched-off ones included

/** Example values for the template's own fields (shown as placeholders). */
export const PLACEHOLDERS = {
  colour: 'e.g. Golden Yellow',
  shape: 'e.g. Oval',
  transparency: 'e.g. Transparent',
  hardness: 'e.g. 9 (Mohs)',
  magnification: 'e.g. 10× loupe',
  treatment: 'e.g. No indication of heating',
  remark: 'e.g. Certified natural gemstone',
  on_behalf: 'Customer or company name',
  weight: 'e.g. 5.25 Cts (5.8 Ratti)',
  cut: 'e.g. Brilliant',
  ri: 'e.g. 1.762 – 1.770',
  specific_gravity: 'e.g. 3.99 – 4.01',
  observation: 'e.g. Natural silk inclusions',
  origin: 'e.g. Ceylon (Sri Lanka)',
  mukhi: 'e.g. 5 Mukhi',
  size: 'e.g. 18.2 mm',
  test_method: 'e.g. X-ray and visual',
};

// Same rule as plan_rows() on the server: left column first, the right one never longer,
// rows move closer together (down to 44.5 px apart) when more than 14 fields are printed.
const ROW_PITCH = 53;
const MIN_ROW_PITCH = 44.5;
const FIRST_BASELINE = 642;
const LAST_BASELINE = [1013, 909];

/** How many printed fields go in the left and right column; null if they can't all fit. */
export function planColumns(n) {
  if (n <= 0) return { left: 0, right: 0 };
  for (let pitch = ROW_PITCH; pitch >= MIN_ROW_PITCH - 1e-9; pitch -= 0.5) {
    const capLeft = Math.floor((LAST_BASELINE[0] - FIRST_BASELINE) / pitch + 1e-9) + 1;
    const capRight = Math.floor((LAST_BASELINE[1] - FIRST_BASELINE) / pitch + 1e-9) + 1;
    const right = Math.min(capRight, Math.floor(n / 2));
    const left = n - right;
    if (left <= capLeft) return { left, right };
  }
  return null;
}

/** A new field id the server accepts: lowercase letters, digits, '-' (max 40). */
export function newFieldId() {
  return `custom-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

export function layoutFromType(type) {
  if (!type) return null;
  return {
    name: type.name,
    name_label: type.name_label,
    photo_label: type.photo_label,
    fields: (type.fields || []).map((f) => ({ id: f.id, label: f.label, icon: f.icon, enabled: f.enabled !== false })),
  };
}

const tidy = (v) => String(v ?? '').replace(/\s+/g, ' ').trim();

/** The editable parts of a layout, tidied — what gets saved to a type. */
export function layoutPayload(layout) {
  return {
    name: tidy(layout.name),
    name_label: tidy(layout.name_label),
    photo_label: tidy(layout.photo_label),
    fields: layout.fields.map((f) => ({ id: f.id, label: tidy(f.label), icon: f.icon, enabled: !!f.enabled })),
  };
}

export function sameLayout(a, b) {
  if (!a || !b) return a === b;
  return JSON.stringify(layoutPayload(a)) === JSON.stringify(layoutPayload(b));
}

/** Everything sent to the server for the preview and for issuing the certificate. */
export function certificateData({ base, values, layout, typeId, customLayout, extras }) {
  const data = {};
  Object.entries({ ...base, ...(extras || {}) }).forEach(([k, v]) => {
    const t = tidy(v);
    if (t) data[k] = t;
  });
  if (customLayout && layout) {
    data.title = tidy(layout.name);
    data.name_label = tidy(layout.name_label);
    data.photo_label = tidy(layout.photo_label);
    if (typeId) data.type_id = typeId;
    data.rows = layout.fields
      .filter((f) => f.enabled)
      .map((f) => ({ id: f.id, label: tidy(f.label), icon: f.icon, value: tidy(values[f.id]) }));
  } else {
    // Templates whose fields can't be changed: the template's own fields, by their old keys
    Object.entries(values).forEach(([k, v]) => {
      const t = tidy(v);
      if (t) data[k] = t;
    });
  }
  return data;
}
