import { Link } from "react-router";
import { ArrowLeftRight, Bell, MapPin } from "lucide-react";
import { Input } from "~/components/ui/input";
import type { RentalListing } from "~/sites/team/lib/rental-listings";

type Links = NonNullable<RentalListing["show_with"]>;
type Policy = NonNullable<RentalListing["resident_policy"]>;
const select = "min-h-10 rounded-md border bg-background px-2 text-sm shadow-xs";

export function ShowTogether({
  draft,
  listings,
  set,
  today,
}: {
  draft: RentalListing;
  listings: RentalListing[];
  set: <K extends keyof RentalListing>(key: K, value: RentalListing[K]) => void;
  today: string;
}) {
  const links = draft.show_with ?? {};
  const policy = draft.resident_policy ?? { mode: "normal" };
  const peers = listings.filter((other) => other.unit !== draft.unit && !other.off_market_on);
  function change(unit: string, link?: Links[string]) {
    const next = { ...links };
    if (link) next[unit] = link;
    else delete next[unit];
    set("show_with", next);
  }
  return (
    <section className="space-y-5 rounded-xl border p-4 text-sm" aria-label="Shared showings">
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-3">
          <h3 className="flex items-center gap-2 font-semibold">
            <MapPin className="size-4" />
            Show together
          </h3>
          <Link className="text-xs underline underline-offset-4" to="/team/leads/overview#shared">
            How it works
          </Link>
        </div>
        <p className="text-xs leading-5 text-muted-foreground">
          One agent, one meeting place, one 30-minute visit. Choose apartments close enough to walk between.
        </p>
        {Object.entries(links).map(([key, link]) => (
          <div key={key} className="space-y-2 rounded-lg bg-muted/50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <strong>{key}</strong>{" "}
                <span className="text-xs text-muted-foreground">{peers.find((p) => p.unit === key)?.address}</span>
              </div>
              <select
                aria-label={`Include ${key}`}
                className={select}
                value={link.mode}
                onChange={(e) =>
                  change(key, e.target.value ? { ...link, mode: e.target.value as Links[string]["mode"] } : undefined)
                }
              >
                <option value="auto">Include automatically</option>
                <option value="offer">Offer to leads</option>
                <option value="">Remove link</option>
              </select>
            </div>
            <p className="text-xs leading-5">
              {link.mode === "auto"
                ? "New visits include this unit and queue its resident notice when eligible."
                : "Suggest this unit to interested leads. Residents get a notice only when it’s added."}
            </p>
            <label className="flex min-h-8 items-center gap-2 text-xs">
              <input
                className="size-4"
                type="checkbox"
                checked={link.reciprocal}
                onChange={(e) => change(key, { ...link, reciprocal: e.target.checked })}
              />
              <ArrowLeftRight className="size-3.5" />
              Apply both ways
            </label>
          </div>
        ))}
        {peers.some((p) => !links[p.unit]) ? (
          <select
            className={select + " w-full"}
            value=""
            aria-label="Link another apartment"
            onChange={(e) => e.target.value && change(e.target.value, { mode: "offer", reciprocal: true })}
          >
            <option value="">+ Link another apartment</option>
            {peers
              .filter((p) => !links[p.unit])
              .map((p) => (
                <option key={p.unit} value={p.unit}>
                  {p.unit} · {p.address}
                  {p.asking_rent ? " · $" + p.asking_rent.toLocaleString("en-US") : ""}
                </option>
              ))}
          </select>
        ) : (
          !peers.length && (
            <p className="text-xs text-muted-foreground">Activate a second listing to link apartments.</p>
          )
        )}
      </div>
      <div className="space-y-2 border-t pt-4">
        <label className="flex flex-wrap items-center justify-between gap-2">
          <span className="flex items-center gap-2 font-medium">
            <Bell className="size-4" />
            Resident notices
          </span>
          <select
            className={select}
            value={policy.mode}
            onChange={(e) => set("resident_policy", { mode: e.target.value as Policy["mode"] })}
          >
            <option value="normal">Normal</option>
            <option value="vacant">Confirmed vacant</option>
            <option value="paused">Pause for specific dates</option>
          </select>
        </label>
        {policy.mode === "paused" && (
          <>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="min-w-0 text-xs">
                First showing date
                <Input
                  type="date"
                  required
                  value={policy.start ?? ""}
                  onChange={(e) => set("resident_policy", { ...policy, start: e.target.value || null })}
                />
              </label>
              <label className="min-w-0 text-xs">
                Through (inclusive)
                <Input
                  type="date"
                  required
                  min={policy.start ?? undefined}
                  value={policy.end ?? ""}
                  onChange={(e) => set("resident_policy", { ...policy, end: e.target.value || null })}
                />
              </label>
            </div>
            <p className="text-xs font-medium rounded-md border border-amber-300 bg-amber-50 p-2 text-amber-950">
              {policy.end && policy.end < today
                ? "Pause ended. Normal notices apply."
                : "Only pause by prior arrangement. Notices resume automatically for visits after the last date."}
            </p>
          </>
        )}
        {policy.mode === "vacant" && (
          <p className="text-xs font-medium rounded-md border border-amber-300 bg-amber-50 p-2 text-amber-950">
            Use only after move-out. No resident texts. Staff can add this unit to an existing showing at short notice.
          </p>
        )}
        <p className="text-xs leading-5 text-muted-foreground">
          Applies when adding a unit to a visit. Existing bookings keep their notice arrangements. Private to the team.
        </p>
      </div>
    </section>
  );
}
