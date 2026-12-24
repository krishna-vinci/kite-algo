import { cn } from "@/lib/utils";

type SectionLabelProps = Readonly<{
  eyebrow?: string;
  /** Optional: pages with a breadcrumb header drop it to avoid naming the page twice. */
  title?: string;
  description?: string;
  className?: string;
}>;

export function SectionLabel({ eyebrow, title, description, className }: SectionLabelProps) {
  return (
    <div className={cn("space-y-1", className)}>
      <h1 className="text-xl font-semibold tracking-tight">{title ?? eyebrow}</h1>
      {description ? <p className="max-w-2xl text-muted-foreground">{description}</p> : null}
    </div>
  );
}
