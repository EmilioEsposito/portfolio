import { Link } from "react-router";

import { LeasingOverview } from "~/components/leasing-overview";
import { teamTitle } from "~/sites/team/lib/team-meta";

export const meta = () => [{ title: teamTitle("How the lead agent works") }];

// How the lead agent works, for the team: the same overview the portfolio's
// write-up shows (~/components/leasing-overview), under the team's own
// introduction and links.

export default function LeadAgentOverview() {
  return (
    <>
      <h1 className="mb-2 text-2xl font-semibold tracking-tight">How it works</h1>
      <p className="mb-7 max-w-3xl text-base leading-7 text-muted-foreground">
        Follow a Zillow inquiry from the first email to a booked showing. See what the AI handles and when the team steps in.
      </p>
      <LeasingOverview />
      <footer className="mt-9 flex flex-wrap gap-x-6 gap-y-3 border-t pt-5 text-sm">
        <Link to="/team/leads" className="underline underline-offset-4">Lead inbox</Link>
        <Link to="/team/leads/listings" className="underline underline-offset-4">Rental units</Link>
        <Link to="/team/leads/settings" className="underline underline-offset-4">AI lead agent</Link>
        <Link to="/team/leads/bookings" className="underline underline-offset-4">Bookings</Link>
        <Link to="/team/chat" className="underline underline-offset-4">Agent conversations</Link>
      </footer>
    </>
  );
}
