'use client';

import { ReactNode, useEffect, useRef } from 'react';
import { TriangleAlert } from 'lucide-react';
import { Button } from '@/src/components/ui';

interface ConfirmDialogProps {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Asks before an action that cannot be undone. Render it only while asking.
 *
 * Built on the native <dialog>, which keeps keyboard focus inside and closes on
 * Escape. Cancel comes first so that it, not the action, receives focus.
 */
export function ConfirmDialog({ title, children, confirmLabel, onConfirm, onCancel }: ConfirmDialogProps) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  return (
    <dialog
      ref={ref}
      role="alertdialog"
      aria-labelledby="confirm-dialog-title"
      aria-describedby="confirm-dialog-message"
      onCancel={event => { event.preventDefault(); onCancel(); }}
      onClick={event => { if (event.target === event.currentTarget) onCancel(); }}
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl bg-white p-0 shadow-2xl backdrop:bg-black/40 backdrop:backdrop-blur-sm"
    >
      <div className="p-6">
        <div className="flex items-start gap-4">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-red-50 text-danger">
            <TriangleAlert size={20} aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <h2 id="confirm-dialog-title" className="text-lg font-bold text-neutral-900">{title}</h2>
            <div id="confirm-dialog-message" className="mt-1.5 text-sm leading-relaxed text-neutral-600">{children}</div>
          </div>
        </div>
        <div className="mt-6 flex gap-3">
          <Button type="button" variant="outline" fullWidth onClick={onCancel}>Cancel</Button>
          <Button type="button" variant="danger" fullWidth onClick={onConfirm}>{confirmLabel}</Button>
        </div>
      </div>
    </dialog>
  );
}
