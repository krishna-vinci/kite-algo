"use client";

import Link from "next/link";
import { useStrategyLinks } from "@/features/ideas/hooks/use-strategy-links";
import { useSearchParams } from "next/navigation";
import { ChevronRightIcon, PlusIcon } from "lucide-react";
import { Suspense, type ReactNode } from "react";

import { Empty, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ModeTag } from "@/features/ideas/components/parts";
import { currentBook, markTime } from "@/features/ideas/lib/pnl";
import { useCachedMarks, useIdeas } from "@/features/ideas/hooks/use-ideas";
import { attentionWord, stateTone, stateWord } from "@/features/ideas/lib/model";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { authorityLabel, executionModeLabel } from "@/features/strategies/lib/modes";
import { canApprove, needsYou } from "@/features/strategies/lib/v2-model";
import { isSameDay } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { IdeaActivity, IdeaBook, IdeaRow, SetupMode } from "@/lib/strategy-ideas/types";
import { cn } from "@/lib/utils";

/** Real money always comes first, and the two are never added together. */
export const MODES: { mode: SetupMode; title: string; note?: string }[] = [
  { mode: "live", title: "Real money" },
  { mode: "paper", title: "Practice", note: "Simulated" },
];

export const plural = (count: number, word: string) => `${count} ${count === 1 ? word : `${word}s`}`;

const ROW = "px-4 py-3 hover:bg-secondary/40 focus-visible:-outline-offset-2 @3xl:py-2.5";
const GRID = "@3xl:grid-cols-[minmax(0,1fr)_130px_120px_120px_16px]";

export function ModeHeading({ mode, aside }: Readonly<{ mode: SetupMode; aside?: ReactNode }>) {
  const { title, note } = MODES.find((item) => item.mode === mode) ?? MODES[1];
  return (
    <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
      <h2 className={cn("text-base font-semibold", mode === "live" && "text-live")}>
        {title}
        {note ? <span className="ml-2 text-[13px] font-normal text-muted-foreground">{note}</span> : null}
      </h2>
      {aside ? <span className="text-xs text-dim">{aside}</span> : null}
    </div>
  );
}

/** A server amount. An unknown amount is a dash that is also read out, never a zero. */
export function Money({ value, className }: Readonly<{ value: number | null | undefined; className?: string }>) {
  const known = value != null && Number.isFinite(value);
  return (
    <>
      <span aria-hidden={known ? undefined : true}>
        <Pnl value={value} className={className} />
      </span>
      {known ? null : <span className="sr-only">Not available</span>}
    </>
  );
}

export function MoneyHeader({ first }: Readonly<{ first: string }>) {
  return (
    <div aria-hidden className={cn("hidden gap-x-4 border-b px-4 py-2 text-xs text-dim @3xl:grid", GRID)}>
      <span>{first}</span>
      <span>Status</span>
      <span className="text-right">Today</span>
      <span className="text-right">Total</span>
    </div>
  );
}

type RowProps = { href: string; title: ReactNode; meta?: ReactNode; status?: ReactNode };

function RowName({ title, meta }: Readonly<Pick<RowProps, "title" | "meta">>) {
  return (
    <span className="min-w-0">
      <span className="flex flex-wrap items-center gap-x-2 text-sm font-medium break-words">{title}</span>
      {meta ? <span className="block text-xs text-muted-foreground">{meta}</span> : null}
    </span>
  );
}

const Chevron = () => <ChevronRightIcon className="hidden size-4 text-dim @3xl:block" aria-hidden />;

/** A link row with P&L for exactly one book. */
export function MoneyRow({ href, title, meta, status, today, total }: Readonly<RowProps & { today: number | null | undefined; total: number | null | undefined }>) {
  const links = useStrategyLinks();
  return (
    <li className="border-b last:border-b-0">
      <Link href={links.detail(href)} className={cn(ROW, "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2", GRID)}>
        <RowName title={title} meta={meta} />
        <span className="self-start @3xl:self-center">{status}</span>
        <span className="@3xl:text-right">
          <span className="block text-xs text-dim @3xl:sr-only">Today</span>
          <Money value={today} className="text-base font-semibold" />
        </span>
        <span className="text-right">
          <span className="block text-xs text-dim @3xl:sr-only">Total</span>
          <Money value={total} className="text-base font-semibold" />
        </span>
        <Chevron />
      </Link>
    </li>
  );
}

/** A link row without money, for when the amount is shown elsewhere or its book is not known. */
export function PlainRow({ href, title, meta, status }: Readonly<RowProps>) {
  const links = useStrategyLinks();
  return (
    <li className="border-b last:border-b-0">
      <Link href={links.detail(href)} className={cn(ROW, "flex items-center gap-4")}>
        <span className="min-w-0 flex-1">
          <RowName title={title} meta={meta} />
        </span>
        {status}
        <Chevron />
      </Link>
    </li>
  );
}

/** A problem first, then the state, then an open trade or approval the state does not show by itself. */
function ActivityStatus({ activity, open }: Readonly<{ activity: IdeaActivity; open: number }>) {
  const { state, needs_attention: needs, approvals_waiting: approvals } = activity;
  // "Idle" next to a problem or an open trade would only confuse.
  const showState = state !== "idle" || (!needs && open === 0);
  return (
    <span className="flex flex-col items-start">
      {needs ? <StateLabel tone="red">Needs you</StateLabel> : null}
      {showState ? <StateLabel tone={stateTone(state)}>{state === "open" && open > 1 ? `${open} open` : stateWord(state)}</StateLabel> : null}
      {open > 0 && state !== "open" ? <StateLabel tone="ok">{open} open</StateLabel> : null}
      {approvals && state !== "waiting" ? <StateLabel tone="wait">Needs approval</StateLabel> : null}
    </span>
  );
}

/** Shown when a read failed. By default: older figures are still on screen. */
export function StaleNotice({ onRetry, children = "Could not refresh. These figures may be old." }: Readonly<{ onRetry: () => void; children?: ReactNode }>) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-3 text-warn">
      <span className="min-w-0">{children}</span>
      <Button size="sm" variant="outline" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}

const ideaHref = (idea: IdeaRow) => `/strategies/ideas/${encodeURIComponent(idea.id)}`;
const bookOf = (idea: IdeaRow, mode: SetupMode) => idea.books?.find((book) => book.mode === mode);
const isSorted = (idea: IdeaRow) => MODES.some(({ mode }) => bookOf(idea, mode));

/** Problems, then approvals, then open trades. The rest keep the server's order. */
function urgency(book: IdeaBook): number {
  if (book.needs_attention) return 0;
  if (book.approvals_waiting || book.state === "waiting") return 1;
  return book.open_run_count > 0 || book.state === "open" ? 2 : 3;
}

function BookRow({ idea, book, now, tagged = false }: Readonly<{ idea: IdeaRow; book: IdeaBook; now: Date; tagged?: boolean }>) {
  const sole = idea.status === "active" && idea.setup_count === 1 && idea.books?.length === 1 &&
    book.setup_count === 1 && idea.sole_setup_id;
  const asOf = book.open_run_count || !isSameDay(book.as_of, now) ? markTime(book.as_of, now) : "";
  const meta = [book.setup_count === 1 ? "" : plural(book.setup_count, "setup"), authorityLabel(book.authorization_mode), asOf ? `As of ${asOf}` : ""];
  return (
    <MoneyRow
      href={sole ? `/strategies/${encodeURIComponent(sole)}?idea=${encodeURIComponent(idea.id)}` : ideaHref(idea)}
      title={tagged ? <>{idea.name} <ModeTag mode={book.mode} /></> : idea.name}
      meta={meta.filter(Boolean).join(" · ")}
      status={<ActivityStatus activity={book} open={book.open_run_count} />}
      today={book.pnl_today}
      total={book.pnl_total}
    />
  );
}

function UnsortedRow({ idea }: Readonly<{ idea: IdeaRow }>) {
  return (
    <PlainRow
      href={ideaHref(idea)}
      title={idea.name}
      meta={idea.setup_count === 0 ? "No setups yet" : "P&L hidden: Real or Practice not reported"}
      status={<ActivityStatus activity={idea} open={idea.open_run_count} />}
    />
  );
}

/** What is wrong and where, one tap from the setup itself. */
function NeedsYou({ rows }: Readonly<{ rows: StrategyRowV2[] }>) {
  if (rows.length === 0) return null;
  return (
    <section aria-label="Needs you">
      <h2 className="mb-2 text-base font-semibold">Needs you ({rows.length})</h2>
      <Surface className="@container">
        <ul aria-label="Setups that need you">
          {rows.map((row) => (
            <PlainRow
              key={row.strategy_id}
              href={`/strategies/${encodeURIComponent(row.strategy_id)}`}
              title={
                <>
                  <span className="min-w-0">{row.name}</span>
                  {row.mode === "live" || row.mode === "paper" ? (
                    <ModeTag mode={row.mode} />
                  ) : (
                    <span className="text-xs text-muted-foreground">{executionModeLabel(row.mode)}</span>
                  )}
                  <StateLabel tone="red">{attentionWord(row.needs_action?.code ?? "")}</StateLabel>
                </>
              }
              meta={row.needs_action?.text}
            />
          ))}
        </ul>
      </Surface>
    </section>
  );
}

function ModeLinks({ current }: Readonly<{ current: SetupMode | undefined }>) {
  const links = [
    { mode: undefined, href: "/strategies", label: current ? "Show all" : "All" },
    ...MODES.map(({ mode, title }) => ({ mode, href: `/strategies?mode=${mode}`, label: title })),
  ];
  return (
    <nav aria-label="Show strategies" className="flex border-b">
      {links.map(({ mode, href, label }) => (
        <Link
          key={href}
          href={href}
          aria-current={mode === current ? "page" : undefined}
          className={cn(
            "-mb-px border-b-2 px-3 py-2.5 text-[13px] font-medium",
            mode !== current
              ? "border-transparent text-muted-foreground hover:text-foreground"
              : mode === "live"
                ? "border-live text-live"
                : "border-foreground text-foreground",
          )}
        >
          {label}
        </Link>
      ))}
    </nav>
  );
}

function ModeSection({ mode, ideas, unsorted, now }: Readonly<{ mode: SetupMode; ideas: IdeaRow[]; unsorted: boolean; now: Date }>) {
  const title = mode === "live" ? "Real money" : "Practice";
  const rows = ideas
    .flatMap((idea) => {
      const book = bookOf(idea, mode);
      return book ? [{ idea, book }] : [];
    })
    .sort((a, b) => urgency(a.book) - urgency(b.book));
  return (
    <section aria-label={title}>
      <ModeHeading mode={mode} />
      {rows.length === 0 ? (
        <p className="text-muted-foreground">
          {unsorted ? "None confirmed. See Other strategies below." : mode === "live" ? "No strategies use real money." : "No practice strategies."}
        </p>
      ) : (
        <Surface className={cn("@container", mode === "live" && "border-live-border")}>
          <MoneyHeader first="Strategy" />
          <ul aria-label={`${title} strategies`}>
            {rows.map(({ idea, book }) => (
              <BookRow key={idea.id} idea={idea} book={book} now={now} />
            ))}
          </ul>
        </Surface>
      )}
    </section>
  );
}

function Archived({ ideas, modes, now }: Readonly<{ ideas: IdeaRow[]; modes: SetupMode[]; now: Date }>) {
  const shown = ideas.filter((idea) => !isSorted(idea) || modes.some((mode) => bookOf(idea, mode)));
  if (shown.length === 0) return null;
  // An open trade or a problem must not be hidden behind a closed fold.
  const open = shown.some((idea) => idea.open_run_count > 0);
  const needs = shown.some((idea) => idea.needs_attention || idea.books?.some((book) => book.needs_attention));
  return (
    <details open={open || needs} className="group">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1 py-2 text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
        <ChevronRightIcon className="size-4 group-open:rotate-90" aria-hidden />
        Archived ({shown.length})
        {open ? <span className="text-warn">, still has open trades</span> : needs ? <span className="text-loss">, needs you</span> : null}
      </summary>
      <Surface className="@container mt-1">
        <MoneyHeader first="Strategy" />
        <ul aria-label="Archived strategies">
          {shown.flatMap((idea) =>
            isSorted(idea)
              ? modes.flatMap((mode) => {
                  const book = bookOf(idea, mode);
                  return book ? [<BookRow key={`${idea.id}-${mode}`} idea={idea} book={book} now={now} tagged />] : [];
                })
              : [<UnsortedRow key={idea.id} idea={idea} />],
          )}
        </ul>
      </Surface>
    </details>
  );
}

function NewStrategy({ secondary }: Readonly<{ secondary: boolean }>) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant={secondary ? "outline" : "default"}>
          <PlusIcon className="size-4" aria-hidden />
          New strategy
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuItem asChild>
          <Link href="/options">
            Options
            <span className="text-xs text-muted-foreground">Build a trade from the option chain</span>
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/strategies/new">
            Code
            <span className="text-xs text-muted-foreground">Write your own rules</span>
          </Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function IdeasList() {
  const wanted = useSearchParams().get("mode");
  const only = MODES.find((item) => item.mode === wanted);
  const modes = only ? [only.mode] : MODES.map((item) => item.mode);
  const now = useNow();
  const all = useIdeas("all");
  const approvals = useStrategiesV2();
  const overview = approvals.data?.strategies ?? [];
  const marks = useCachedMarks(
    (all.data?.items ?? []).filter((idea) => idea.sole_setup_id || idea.books?.some((book) => book.sole_setup_id)).map((idea) => idea.id),
  );
  const waiting = overview.filter(canApprove).length;
  // Real-money problems also show in the Practice view, so a filter never hides them.
  const problems = overview
    .filter((row) => needsYou(row) && (only?.mode !== "live" || row.mode === "live"))
    .sort((a, b) => Number(b.mode === "live") - Number(a.mode === "live"));

  const items = (all.data?.items ?? []).map((idea) => ({
    ...idea,
    // After a failed refresh the last overview still counts. Its own time decides, as on the setup page.
    books: idea.books?.map((book) => currentBook(idea, book, overview, marks)),
  }));
  const active = items.filter((idea) => idea.status !== "archived");
  const unsorted = active.filter((idea) => !isSorted(idea));

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Strategies"
        description="P&L before charges. Total includes open trades."
        actions={
          <>
            {waiting > 0 ? (
              <Button asChild>
                <Link href="/strategies/approvals">{waiting} to approve</Link>
              </Button>
            ) : approvals.isError ? (
              <Button variant="outline" asChild>
                <Link href="/strategies/approvals">Check approvals</Link>
              </Button>
            ) : null}
            <NewStrategy secondary={waiting > 0} />
          </>
        }
      />
      {approvals.isError ? (
        <StaleNotice onRetry={() => void approvals.refetch()}>Could not check for problems and approvals. Some may be missing here.</StaleNotice>
      ) : null}
      <NeedsYou rows={problems} />
      <ModeLinks current={only?.mode} />
      {all.isLoading ? (
        <Surface>
          <LoadingRows rows={4} />
        </Surface>
      ) : !all.data ? (
        <Surface>
          <LoadError what="your strategies" onRetry={() => void all.refetch()} />
        </Surface>
      ) : (
        <>
          {all.isError ? <StaleNotice onRetry={() => void all.refetch()} /> : null}
          {active.length === 0 ? (
            <Surface>
              <Empty title="No active strategies" />
            </Surface>
          ) : (
            modes.map((mode) => (
              <ModeSection key={mode} mode={mode} ideas={active} unsorted={unsorted.some((idea) => idea.setup_count > 0)} now={now} />
            ))
          )}
          {unsorted.length > 0 ? (
            <section aria-label="Other strategies">
              <h2 className="mb-2 text-base font-semibold">Other strategies</h2>
              <Surface className="@container">
                <ul aria-label="Other strategies">
                  {unsorted.map((idea) => (
                    <UnsortedRow key={idea.id} idea={idea} />
                  ))}
                </ul>
              </Surface>
            </section>
          ) : null}
          <Archived ideas={items.filter((idea) => idea.status === "archived")} modes={modes} now={now} />
        </>
      )}
    </div>
  );
}

/** Strategies in two separate lists, Real money then Practice. `?mode=live` or `?mode=paper` shows one of them. */
export function IdeasListPage() {
  return (
    <Suspense
      fallback={
        <Surface>
          <LoadingRows rows={4} />
        </Surface>
      }
    >
      <IdeasList />
    </Suspense>
  );
}
