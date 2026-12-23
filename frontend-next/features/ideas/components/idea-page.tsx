"use client";

import Link from "next/link";
import { ChevronLeftIcon, ChevronRightIcon, MoreHorizontalIcon, PlusIcon } from "lucide-react";
import { useRef, useState, type ReactNode, type Ref } from "react";
import { toast } from "sonner";

import { Empty, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { ActivityStatus, ModeHeading, MODES, Money, MoneyHeader, MoneyRow, PlainRow, StaleNotice } from "@/features/ideas/components/ideas-list-page";
import { Sparkline } from "@/features/ideas/components/parts";
import { useIdea, usePatchIdea } from "@/features/ideas/hooks/use-ideas";
import { attentionWord, bestIndex, curveValues, entryText, exitsText, lotsText, nextText, stateTone, stateWord, withLiveAttention } from "@/features/ideas/lib/model";
import { StateLabel } from "@/features/strategies/components/strategy-parts";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { authorityLabel } from "@/features/strategies/lib/modes";
import { dayAndTime, signedRupees } from "@/lib/format";
import { moneyOrDash, percentOf } from "@/lib/journal/format";
import { useNow } from "@/lib/owner/queries";
import type { CompareRow, IdeaBook, SetupMode, SetupRow } from "@/lib/strategy-ideas/types";
import { cn } from "@/lib/utils";

const setupHref = (setup: SetupRow, ideaId: string) => `/strategies/${encodeURIComponent(setup.id)}?idea=${encodeURIComponent(ideaId)}`;

const needsApproval = (setup: SetupRow) => setup.needs_approval ?? setup.state === "waiting";

function SetupStatus({ setup }: Readonly<{ setup: SetupRow }>) {
  const waiting = needsApproval(setup);
  if (setup.open_run || waiting || setup.attention) {
    return (
      <span className="flex flex-col items-start">
        {setup.attention ? <StateLabel tone="red">{attentionWord(setup.attention.code)}</StateLabel> : null}
        {setup.open_run ? <StateLabel tone="ok">Open</StateLabel> : null}
        {waiting ? <StateLabel tone="wait">Needs approval</StateLabel> : null}
      </span>
    );
  }
  const next = nextText(setup).text;
  return next.startsWith("Next ") ? (
    <span className="text-[13px] text-muted-foreground">{next}</span>
  ) : (
    <StateLabel tone={stateTone(setup.state)}>{stateWord(setup.state)}</StateLabel>
  );
}

function setupMeta(setup: SetupRow): ReactNode {
  const facts = [setup.underlying, setup.entry ? entryText(setup.entry) : null, lotsText(setup.lots), authorityLabel(setup.authorization_mode)];
  const reason = setup.attention?.text ?? setup.state_reason;
  return (
    <>
      {facts.filter(Boolean).join(" · ")}
      {reason ? <span className={cn("block", setup.attention && "text-loss")}>{reason}</span> : null}
    </>
  );
}

type Line = { label: string; show: (setup: SetupRow, row: CompareRow | undefined) => ReactNode; rank?: (setup: SetupRow, row: CompareRow | undefined) => number | null };

const LINES: Line[] = [
  { label: "Exits", show: (setup) => exitsText(setup.exits) },
  { label: "Closed trades", show: (setup, row) => row?.trades ?? setup.trades },
  { label: "Win rate", show: (setup, row) => percentOf(row ? row.win_rate : setup.win_rate, 0), rank: (setup, row) => (row ? row.win_rate : setup.win_rate) },
  { label: "Average per trade", show: (_, row) => <Money value={row?.expectancy} />, rank: (_, row) => row?.expectancy ?? null },
  { label: "Max drawdown", show: (_, row) => moneyOrDash(row?.max_drawdown), rank: (_, row) => (row?.max_drawdown == null ? null : -row.max_drawdown) },
  { label: "Net", show: (setup, row) => <Money value={row ? row.net : setup.net} />, rank: (setup, row) => (row ? row.net : setup.net) },
  { label: "Trend", show: (setup, row) => <Sparkline values={curveValues(row?.equity_curve)} label={`Closed-trade result over time for ${setup.label}`} /> },
];

/** Closed-trade results of the setups in one book. Real and Practice setups are never ranked against each other. */
function Compare({ setups, compare, title }: Readonly<{ setups: SetupRow[]; compare: CompareRow[]; title: string }>) {
  const rows = setups.map((setup) => ({ setup, row: compare.find((item) => item.setup_id === setup.id) }));
  return (
    <details className="group mt-2">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1 py-2 text-[13px] font-medium text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
        <ChevronRightIcon className="size-4 group-open:rotate-90" aria-hidden />
        {setups.length > 1 ? "Compare setups" : "Closed trades and exits"}
      </summary>
      <p className="mb-2 text-xs text-muted-foreground">Closed trades only, after charges. This can differ from Total P&amp;L.</p>
      <Surface>
        <div role="region" aria-label={`${title} closed trades`} tabIndex={0} className="overflow-x-auto focus-visible:-outline-offset-2">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="border-b">
                <th scope="col" className="px-4 py-2 text-left font-normal text-dim">
                  <span className="sr-only">Measure</span>
                </th>
                {rows.map(({ setup }) => (
                  <th key={setup.id} scope="col" className="min-w-36 px-4 py-2 text-left font-medium">
                    {setup.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {LINES.map(({ label, show, rank }) => {
                const values = rank ? rows.map(({ setup, row }) => rank(setup, row)) : [];
                const best = values.filter((value) => value != null).length > 1 ? bestIndex(values) : null;
                return (
                  <tr key={label} className="border-b last:border-b-0">
                    <th scope="row" className="px-4 py-2 text-left font-normal whitespace-nowrap text-muted-foreground">
                      {label}
                    </th>
                    {rows.map(({ setup, row }, index) => (
                      <td key={setup.id} className={cn("px-4 py-2", best === index && "font-semibold")}>
                        {show(setup, row)}
                        {best === index ? <span className="ml-1.5 text-xs font-normal text-dim">Best</span> : null}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Surface>
    </details>
  );
}

function BookSection({
  mode,
  book,
  setups,
  compare,
  ideaId,
  now,
}: Readonly<{ mode: SetupMode; book: IdeaBook | undefined; setups: SetupRow[]; compare: CompareRow[]; ideaId: string; now: Date }>) {
  const title = mode === "live" ? "Real money" : "Practice";
  const asOf = book ? dayAndTime(book.as_of, now) : "";
  // With one setup the figures above are already that setup's figures.
  const moneyInRows = setups.length > 1 || !book;
  return (
    <section aria-label={title}>
      <ModeHeading mode={mode} aside={asOf ? `As of ${asOf}` : null} />
      {book ? (
        <StatGrid label={`${title} P&L`} className={cn("mb-3 lg:grid-cols-2", mode === "live" && "border-live-border")}>
          <Stat label="P&L today" note={book.pnl_at_start ? `Started at ${signedRupees(book.pnl_at_start)}` : "Before charges"}>
            <Money value={book.pnl_today} />
          </Stat>
          <Stat label="Total P&L" note="Before charges, with open trades">
            <Money value={book.pnl_total} />
          </Stat>
        </StatGrid>
      ) : (
        <p className="mb-2 text-[13px] text-muted-foreground">{title} total is not available.</p>
      )}
      {setups.length > 0 ? (
        <>
          <Surface className="@container">
            {moneyInRows ? <MoneyHeader first="Setup" /> : null}
            <ul aria-label={`${title} setups`}>
              {setups.map((setup) => {
                const row = { href: setupHref(setup, ideaId), title: setup.label, meta: setupMeta(setup), status: <SetupStatus setup={setup} /> };
                return moneyInRows ? (
                  <MoneyRow key={setup.id} {...row} today={setup.pnl_today} total={setup.pnl_total} />
                ) : (
                  <PlainRow key={setup.id} {...row} />
                );
              })}
            </ul>
          </Surface>
          <Compare setups={setups} compare={compare} title={title} />
        </>
      ) : null}
    </section>
  );
}

function RenameForm({ ideaId, name, inputRef, onDone }: Readonly<{ ideaId: string; name: string; inputRef: Ref<HTMLInputElement>; onDone: () => void }>) {
  const patch = usePatchIdea();
  const [text, setText] = useState(name);

  async function save() {
    const next = text.trim();
    if (!next || next === name) {
      onDone();
      return;
    }
    try {
      await patch.mutateAsync({ ideaId, body: { name: next } });
      onDone();
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <form
      className="mt-3 flex flex-wrap items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <Input ref={inputRef} aria-label="Strategy name" value={text} onChange={(event) => setText(event.target.value)} className="w-full sm:w-72" />
      <Button type="submit" disabled={patch.isPending}>Save</Button>
      <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
    </form>
  );
}

/** One strategy: Real money and Practice as separate sections, each with its P&L, its setups and a comparison on demand. */
export function IdeaPage({ ideaId }: Readonly<{ ideaId: string }>) {
  const query = useIdea(ideaId);
  const live = useStrategiesV2();
  const patch = usePatchIdea();
  const now = useNow();
  const [renaming, setRenaming] = useState(false);
  const renameChosen = useRef(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const moreButton = useRef<HTMLButtonElement>(null);

  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  const detail = query.data;
  if (!detail) {
    return (
      <Surface>
        <LoadError what="this strategy" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }
  const { idea, compare } = detail;
  const setups = detail.setups.map((setup) => withLiveAttention(setup, live.isError ? [] : (live.data?.strategies ?? [])));
  const archived = idea.status === "archived";
  const waiting = idea.state === "waiting" || setups.some(needsApproval);
  const activity = { ...idea, needs_attention: setups.filter((setup) => setup.attention).length };
  const sections = MODES.map(({ mode }) => ({
    mode,
    book: idea.books?.find((item) => item.mode === mode),
    setups: setups.filter((setup) => setup.mode === mode),
  })).filter((section) => section.book || section.setups.length > 0);
  const unknown = setups.filter((setup) => setup.mode !== "live" && setup.mode !== "paper");

  return (
    <div className="flex flex-col gap-6">
      <div>
        <Link href="/strategies" className="mb-2 inline-flex items-center gap-1 text-muted-foreground hover:text-foreground">
          <ChevronLeftIcon className="size-4" aria-hidden />
          Strategies
        </Link>
        <PageHeader
          title={idea.name}
          badge={<ActivityStatus activity={activity} />}
          description={idea.kind === "options" ? "Options strategy" : "Code strategy"}
          actions={
            <>
              {waiting ? (
                <Button variant="outline" asChild>
                  <Link href="/strategies/approvals">Review approvals</Link>
                </Button>
              ) : null}
              {!archived && idea.kind === "code" && setups.length === 1 ? (
                <Button asChild>
                  <Link href={`${setupHref(setups[0], ideaId)}&tab=advanced#strategy-code`}>Edit code</Link>
                </Button>
              ) : null}
              {!archived && idea.kind === "options" ? (
                <Button asChild>
                  <Link href="/options">
                    <PlusIcon className="size-4" aria-hidden />
                    New run
                  </Link>
                </Button>
              ) : null}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button ref={moreButton} variant="outline" size="icon" aria-label="More actions" disabled={patch.isPending}>
                    <MoreHorizontalIcon className="size-4" aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent
                  className="min-w-40"
                  onCloseAutoFocus={(event) => {
                    if (!renameChosen.current) return;
                    // The menu would take focus back to its button; send it to the name field instead.
                    renameChosen.current = false;
                    event.preventDefault();
                    nameInput.current?.focus();
                  }}
                >
                  <DropdownMenuItem
                    onSelect={() => {
                      renameChosen.current = true;
                      setRenaming(true);
                    }}
                  >
                    Rename
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onSelect={() =>
                      void patch
                        .mutateAsync({ ideaId: idea.id, body: { status: archived ? "active" : "archived" } })
                        .catch((error) => toast.error(hostedErrorMessage(error)))
                    }
                  >
                    {archived ? "Restore" : "Archive"}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          }
        />
        {renaming ? (
          <RenameForm
            ideaId={idea.id}
            name={idea.name}
            inputRef={nameInput}
            onDone={() => {
              setRenaming(false);
              moreButton.current?.focus();
            }}
          />
        ) : null}
      </div>

      {query.isError ? <StaleNotice onRetry={() => void query.refetch()} /> : null}

      {sections.map((section) => (
        <BookSection key={section.mode} {...section} compare={compare} ideaId={idea.id} now={now} />
      ))}

      {unknown.length > 0 ? (
        <section aria-label="Mode not known">
          <h2 className="text-base font-semibold">Mode not known</h2>
          <p className="mb-2 text-[13px] text-muted-foreground">P&amp;L is hidden because Real or Practice was not reported.</p>
          <Surface className="@container">
            <ul aria-label="Setups with no known mode">
              {unknown.map((setup) => (
                <PlainRow key={setup.id} href={setupHref(setup, idea.id)} title={setup.label} meta={setupMeta(setup)} status={<SetupStatus setup={setup} />} />
              ))}
            </ul>
          </Surface>
        </section>
      ) : null}

      {sections.length === 0 && unknown.length === 0 ? (
        <Surface>
          <Empty title="No setups yet" />
        </Surface>
      ) : null}
    </div>
  );
}
