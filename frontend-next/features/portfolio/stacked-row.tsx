import type { ReactNode } from "react";

export function StackedRow({
  title,
  note,
  right,
  rightNote,
  below,
}: Readonly<{ title: ReactNode; note: ReactNode; right: ReactNode; rightNote?: ReactNode; below?: ReactNode }>) {
  return (
    <li className="flex flex-wrap justify-between gap-x-6 gap-y-1 px-4 py-3">
      <div className="min-w-0 flex-1 basis-48">
        <p className="font-medium break-words">{title}</p>
        <div className="text-muted-foreground">{note}</div>
      </div>
      <div className="ml-auto text-right">
        <div className="font-medium">{right}</div>
        {rightNote ? <div className="text-muted-foreground">{rightNote}</div> : null}
      </div>
      {below ? <p className="w-full text-loss">{below}</p> : null}
    </li>
  );
}
