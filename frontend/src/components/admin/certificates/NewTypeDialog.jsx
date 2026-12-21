import { useEffect, useState } from 'react';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import { Alert, Button, Field, Input } from '../ui';

/** Asks for the title of a new certificate type (e.g. "Natural Rudraksha"). */
export function NewTypeDialog({ open, initialName, maxChars = 40, saving, error, onSave, onClose }) {
  const [name, setName] = useState(initialName || '');
  useEffect(() => { if (open) setName(initialName || ''); }, [open, initialName]);
  const trimmed = name.replace(/\s+/g, ' ').trim();

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o && !saving) onClose(); }}>
      <DialogContent className="w-[calc(100%-2rem)] max-w-md gap-0 rounded-2xl border-espresso/10 bg-white p-5 shadow-2xl sm:rounded-2xl sm:p-6">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (trimmed && !saving) onSave(trimmed);
          }}
        >
          <DialogHeader className="space-y-0 text-left">
            <DialogTitle className="text-base font-semibold text-espresso">Save as a new certificate type</DialogTitle>
            <DialogDescription className="mt-2 text-sm text-espresso/75">
              The current title, tags and fields are saved under this name, so you can pick them again later.
            </DialogDescription>
          </DialogHeader>
          <Field label="Title printed at the top" htmlFor="new-type-name" className="mt-4" hint="e.g. Natural Rudraksha, Natural Crystal">
            <Input id="new-type-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={maxChars} autoFocus />
          </Field>
          {error && <Alert tone="error" className="mt-3">{error}</Alert>}
          <DialogFooter className="mt-5 gap-2 sm:space-x-0">
            <Button variant="outline" onClick={onClose} disabled={saving}>Cancel</Button>
            <Button type="submit" disabled={!trimmed || saving}>{saving ? 'Saving…' : 'Save type'}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
