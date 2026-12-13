import { Link } from "react-router";
import { LeasingOverview } from "~/components/leasing-overview";
import { teamTitle } from "~/sites/team/lib/team-meta";

export const meta = () => [{ title: teamTitle("Leasing handbook") }];

const steps = [
  [
    "Preparing a listing",
    "Rental units",
    "/team/leads/listings",
    [
      "Check the price, address, lease dates and listing facts before activating. Review the showing links each leasing season.",
      "Use Include automatically only when you expect to show the other apartment routinely. Its residents get notice even if nobody has asked for it yet. Offer to leads keeps it available as a suggestion.",
      "Links work both ways unless you clear Apply both ways. Only direct links count. Linking A to B and B to C does not add C to visits for A.",
    ],
  ],
  [
    "Handling leads",
    "Lead inbox",
    "/team/leads",
    [
      "Check which apartments the lead accepted, the date, the time and the front entrance. Approve the booking reply unchanged to reserve the visit. A suggested apartment becomes requested only after acceptance and booking.",
      "If you edit the wording, make the booking changes separately in Bookings. Check the showing before promising the time. Human approval for a reply and capture of outgoing booking notices are separate controls.",
    ],
  ],
  [
    "Booking by phone",
    "Bookings",
    "/team/leads/bookings",
    [
      "Choose Add a booking and select the first apartment and time. Check any other apartments the caller requested. Only enable texts with their agreement.",
      "A new appointment normally needs at least 24 hours. Existing visits with room can accept another party up to two hours before the start. An unrelated apartment needs a different available agent at that time.",
    ],
  ],
  [
    "Hosting the visit",
    "Showings",
    "/team/leads/bookings",
    [
      "Check the guest list and every apartment’s notice status before leaving. Meet everyone outside the front entrance in the event, even if a guest cancels. Check for late arrivals between stops.",
      "Show the requested apartments. Offer optional stops when they fit the group’s needs and time allows. Mark no-shows promptly so they skip the application text.",
    ],
  ],
  [
    "Resident notices and exceptions",
    "Messages",
    "/team/leads/bookings?view=messages",
    [
      "A queued or captured message has not been sent. If an alert appears, check the residents, delivery status and time. Confirm notice independently before marking it checked. Skip an unresolved apartment and contact anyone who requested it.",
      "Use Confirmed vacant after a verified move-out. Only pause notices by arrangement, for the dates of the visits. A resident being away alone is insufficient. Normal notices resume for later visits. Review existing bookings separately.",
      "If an occupied apartment is too late to add, leave it out. A confirmed vacant extra can be added later by the team. The public booking minimum still applies to new appointments.",
    ],
  ],
  [
    "Cancellations and takedowns",
    "Rental units",
    "/team/leads/listings",
    [
      "Remove a person to cancel just their place. Cancel showing affects everyone. Removing an optional apartment keeps the visit and cancels notice for that apartment if residents were told.",
      "Taking a listing off market clears its links. Review affected guests, especially anyone without texts. Guests visiting other units keep the original meeting place. Recheck the calendar after changes.",
    ],
  ],
] as const;

export default function LeadAgentOverview() {
  return (
    <article className="min-w-0 max-w-5xl space-y-7 pb-10">
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">Leasing handbook</h1>
        <p className="text-muted-foreground">From the first inquiry to the front door.</p>
        <nav
          aria-label="Handbook sections"
          className="flex flex-wrap gap-x-5 gap-y-2 pt-2 text-sm underline underline-offset-4"
        >
          <a href="#shared">Shared visits</a>
          <a href="#team-guide">Team procedures</a>
          <a href="#diagram">How it works</a>
          <a href="#told-title">Notification schedule</a>
        </nav>
      </header>
      <section id="shared" className="scroll-mt-6 space-y-3">
        <h2 className="text-lg font-semibold">Showing multiple apartments</h2>
        <p className="max-w-3xl text-sm leading-6">
          One agent hosts a 30-minute visit. Everyone meets at the first building. Each party counts once toward the
          usual limit of four, however many apartments they requested.
        </p>
        <div className="overflow-hidden rounded-xl border text-sm">
          <div className="space-y-1 bg-muted/50 p-4">
            <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
              Example · Thursday 2 PM · 2 of 4 parties
            </p>
            <strong className="block">Meet outside 900 Example Ave</strong>
          </div>
          <dl className="divide-y">
            {[
              ["900-01", "Requested", "Alex booked this apartment first."],
              ["900-02", "Optional", "Included automatically. Offer it during the visit if it suits the group."],
              [
                "902-03",
                "Requested",
                "Alex accepted an offer to see it too. Sam booked it separately and joins the same visit.",
              ],
            ].map(([unit, status, why]) => (
              <div key={unit} className="grid gap-1 p-4 sm:grid-cols-[11rem_1fr]">
                <dt className="font-medium">
                  {unit} · {status}
                </dt>
                <dd className="text-muted-foreground">{why}</dd>
              </div>
            ))}
          </dl>
        </div>
        <p className="max-w-3xl text-sm leading-6">
          For a one-off stop, open{" "}
          <Link className="underline" to="/team/leads/bookings">
            Bookings
          </Link>{" "}
          and choose <strong>Add unit</strong>. Select <strong>Also requested</strong> beside the guest when you promise
          them that apartment. Adding a guest to an already prepared unit sends no duplicate resident notice.
        </p>
      </section>
      <section id="team-guide" className="scroll-mt-6 space-y-3">
        <h2 className="text-lg font-semibold">Team procedures</h2>
        <div className="divide-y rounded-xl border">
          {steps.map(([title, page, to, items]) => (
            <details key={title} className="p-4 text-sm">
              <summary className="cursor-pointer font-medium">{title}</summary>
              <ul className="my-3 max-w-3xl list-disc space-y-2 pl-5 leading-6 text-muted-foreground">
                {items.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
              <Link className="underline underline-offset-4" to={to}>
                Open {page} →
              </Link>
            </details>
          ))}
        </div>
      </section>
      <section id="diagram" className="scroll-mt-6">
        <h2 className="mb-4 text-lg font-semibold">How it works</h2>
        <LeasingOverview />
      </section>
    </article>
  );
}
