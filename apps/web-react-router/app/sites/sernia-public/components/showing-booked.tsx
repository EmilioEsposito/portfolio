import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";

import { CallLine } from "~/sites/sernia-public/components/call-line";
import {
  type BookingResult,
  type BookingView,
  type LeadBooking,
  NETWORK_MESSAGE,
  PUBLIC_API,
  bookingPlace,
  cancelInTheTextLine,
  fixedLine,
  formatSpan,
  readRefusal,
  sameLinkLine,
  textedLine,
} from "~/sites/sernia-public/lib/showing-booking-page";
import { cancelPath } from "~/sites/sernia-public/lib/showing-cancel-page";

/** When and where, as every confirmation screen shows them. */
function WhenAndWhere({
  view,
}: {
  view: Pick<BookingView, "starts_at" | "ends_at" | "timezone" | "address" | "unit" | "meeting" | "requested_units">;
}) {
  return (
    <dl className="space-y-3 rounded-lg border p-4 text-[15px]">
      <div>
        <dt className="text-sm text-muted-foreground">When</dt>
        <dd className="font-medium">{formatSpan(view.starts_at, view.ends_at, view.timezone)}</dd>
      </div>
      <div>
        <dt className="text-sm text-muted-foreground">Where</dt>
        <dd className="font-medium">
          {view.requested_units && view.requested_units.length > 1
            ? "Viewing " + view.requested_units.join(", ")
            : bookingPlace(view)}
        </dd>
        {view.meeting && (
          <>
            <dt className="mt-3 text-sm text-muted-foreground">Meeting place</dt>
            <dd className="font-medium">Front entrance of {view.meeting}</dd>
            <dd className="mt-1 text-sm">
              Wait outside for your agent. If you’re late, call us and give your agent a few minutes to get back to you.
            </dd>
          </>
        )}
      </div>
    </dl>
  );
}

/**
 * A lead's own link (`?t=`) when their details are already in: when and where,
 * that the text has (or will have) the link to cancel, and the call line for someone the text
 * never reached. The page holds no cancel link itself: a lead's link can be
 * forwarded.
 */
export function ShowingAlreadyBooked({ place, siteKey }: { place: LeadBooking; siteKey: string | null }) {
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">You're booked</h1>
      <WhenAndWhere view={place} />
      <p className="leading-7 text-muted-foreground">
        Plans changed? {cancelInTheTextLine(place)}
      </p>
      <CallLine siteKey={siteKey} lead="Didn't get the text?" tail="." />
    </div>
  );
}

/**
 * After booking: when and where, the number we texted (or will, while the text is
 * captured or waiting) with "Wrong number?
 * Fix it", and a pointer to the cancel link in the text. A fix texts the
 * confirmation to the new number, at most twice per booking (the API says
 * how many are left).
 */
export function ShowingBooked({ result, siteKey }: { result: BookingResult; siteKey: string | null }) {
  const [view, setView] = useState<BookingView>(result.booking);
  const [fixing, setFixing] = useState(false);
  const [mobile, setMobile] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [fieldLine, setFieldLine] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [noMore, setNoMore] = useState(view.corrections_left <= 0);
  const [busy, setBusy] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const id = useId();

  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    if (fixing) input.current?.focus();
  }, [fixing]);

  async function fix(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setProblem(null);
    setFieldLine(null);
    if (!mobile.trim()) {
      setFieldLine("Enter a ten-digit US mobile number.");
      input.current?.focus();
      return;
    }
    setBusy(true);
    try {
      let response: Response;
      try {
        response = await fetch(`${PUBLIC_API}/bookings/mobile`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ cancel_token: result.cancel_token, mobile }),
        });
      } catch {
        setProblem(NETWORK_MESSAGE);
        return;
      }
      const body = await response.json().catch(() => null);
      if (response.ok && body) {
        const next = body as BookingView;
        setView(next);
        setFixing(false);
        setMobile("");
        setNoMore(next.corrections_left <= 0);
        setDone(fixedLine(next));
        return;
      }
      const refusal = readRefusal(response.status, body);
      if (refusal.code === "corrections_used") {
        setFixing(false);
        setNoMore(true);
        return;
      }
      setFieldLine(refusal.fields.mobile ?? null);
      // "Check the marked fields." adds nothing to the line beside the field.
      if (refusal.code !== "invalid" || !refusal.fields.mobile) setProblem(refusal.message);
      input.current?.focus();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold tracking-tight outline-none sm:text-3xl">
        Your showing is booked
      </h1>

      <WhenAndWhere view={view} />

      <div className="space-y-3">
        <p className="leading-7">
          {textedLine(view)}{" "}
          {!noMore && !fixing && (
            <>
              Wrong number?{" "}
              <button
                type="button"
                onClick={() => {
                  setDone(null);
                  setFixing(true);
                }}
                className="font-medium underline underline-offset-4"
              >
                Fix it
              </button>
            </>
          )}
        </p>

        {fixing && (
          <form noValidate onSubmit={fix} className="space-y-3 rounded-lg border p-4">
            <div className="space-y-1.5">
              <label htmlFor={`${id}-mobile`} className="block text-sm font-medium">
                Your mobile
              </label>
              <input
                id={`${id}-mobile`}
                ref={input}
                name="mobile"
                type="tel"
                inputMode="tel"
                autoComplete="tel-national"
                value={mobile}
                onChange={(event) => {
                  setMobile(event.target.value);
                  setFieldLine(null);
                }}
                aria-invalid={Boolean(fieldLine)}
                aria-describedby={fieldLine ? `${id}-mobile-error` : undefined}
                className="block w-full rounded-md border border-input bg-background px-3 py-2 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring aria-[invalid=true]:border-red-600 dark:aria-[invalid=true]:border-red-400"
              />
              {fieldLine && (
                <p id={`${id}-mobile-error`} className="text-sm font-medium text-red-700 dark:text-red-400">
                  {fieldLine}
                </p>
              )}
            </div>
            <div className="flex flex-wrap gap-3">
              <button
                type="submit"
                disabled={busy}
                className="rounded-lg bg-primary px-4 py-2.5 text-sm font-semibold text-primary-foreground hover:bg-primary/90 disabled:opacity-70"
              >
                {busy ? (view.texted ? "Texting…" : "Saving…") : "Text this number"}
              </button>
              <button
                type="button"
                onClick={() => {
                  setFixing(false);
                  setProblem(null);
                  setFieldLine(null);
                }}
                className="rounded-lg border px-4 py-2.5 text-sm font-medium hover:bg-muted"
              >
                Keep {view.mobile}
              </button>
            </div>
          </form>
        )}

        <p role="status" className="text-sm font-medium">
          {problem ? <span className="text-red-700 dark:text-red-400">{problem}</span> : done}
        </p>

        {noMore && <CallLine siteKey={siteKey} lead="To change the number again," tail="." />}
      </div>

      <p className="leading-7 text-muted-foreground">
        Plans changed?{" "}
        <Link to={cancelPath(result.cancel_token)} className="font-medium text-foreground underline underline-offset-4">
          Cancel this showing
        </Link>
        . {sameLinkLine(view)}
      </p>
    </div>
  );
}
