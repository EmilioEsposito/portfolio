import { useReducer, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import type { Route } from "./+types/bookings";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "~/components/ui/tabs";
import { AgentsSection } from "~/sites/team/components/showing-bookings/AgentsSection";
import { BookingControls } from "~/sites/team/components/showing-bookings/BookingControls";
import { CapturedSection } from "~/sites/team/components/showing-bookings/CapturedSection";
import { ConnectionsSection } from "~/sites/team/components/showing-bookings/ConnectionsSection";
import { MessagesSection } from "~/sites/team/components/showing-bookings/MessagesSection";
import { ShowingsSection } from "~/sites/team/components/showing-bookings/ShowingsSection";
import { serniaPublicPagesEnabled } from "~/sites/site";
import type { SettingsView } from "~/sites/team/lib/showing-bookings";
import { teamTitle } from "~/sites/team/lib/team-meta";

export const meta = () => [{ title: teamTitle("Bookings") }];

// Whether this environment serves the public booking pages is the web app's own
// switch (SERNIA_PUBLIC_PAGES_ENABLED), which the API does not know.
export function loader() {
  return { publicPagesOn: serniaPublicPagesEnabled() };
}

export default function BookingSettingsPage({ loaderData }: Route.ComponentProps) {
  // The saved settings, which the sections below the controls read too.
  const [settings, setSettings] = useState<SettingsView | null>(null);
  // Bumped when something elsewhere on the tab changed one of the two lists of messages,
  // so it is read again.
  const [capturedChanges, capturedChanged] = useReducer((count: number) => count + 1, 0);
  const [messageChanges, messagesChanged] = useReducer((count: number) => count + 1, 0);
  const [search, setSearch] = useSearchParams();
  const { hash } = useLocation();
  const view = search.get("view");
  const tab = search.has("calendar") || hash === "#calendar-connections" ? "team"
    : hash.startsWith("#showing-") ? "showings"
    : view === "settings" || view === "team" || view === "messages" ? view : "showings";

  return (
    <div className="max-w-3xl space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Bookings</h1>
        <a className="text-sm text-muted-foreground underline underline-offset-4" href="/team/leads/overview#shared">Showing multiple units</a>
      </div>
      <Tabs
        value={tab}
        onValueChange={(next) => setSearch(next === "showings" ? {} : { view: next }, { preventScrollReset: true })}
        className="space-y-5"
      >
        <TabsList aria-label="Bookings" className="max-w-full [&>button]:px-2 max-sm:[&>button]:text-xs sm:[&>button]:px-3">
          <TabsTrigger value="showings">Showings</TabsTrigger>
          <TabsTrigger value="messages">Messages</TabsTrigger>
          <TabsTrigger value="team">Team</TabsTrigger>
          <TabsTrigger value="settings">Settings</TabsTrigger>
        </TabsList>
        {/* Keep settings and in-progress edits when switching views. */}
        <TabsContent value="showings" forceMount className="data-[state=inactive]:hidden">
          <ShowingsSection
            settings={settings}
            onChanged={() => {
              capturedChanged();
              messagesChanged();
            }}
          />
        </TabsContent>
        <TabsContent value="messages" forceMount className="space-y-6 data-[state=inactive]:hidden">
          <CapturedSection view={settings} changes={capturedChanges} onChanged={messagesChanged} />
          <MessagesSection
            isProduction={settings ? settings.is_production : null}
            changes={messageChanges}
            onChanged={capturedChanged}
          />
        </TabsContent>
        <TabsContent value="team" forceMount className="space-y-6 data-[state=inactive]:hidden">
          <ConnectionsSection />
          <AgentsSection />
        </TabsContent>
        <TabsContent value="settings" forceMount className="space-y-6 data-[state=inactive]:hidden">
          <p className="text-sm text-muted-foreground">
            Set hours, minimum notice and blackout dates in{" "}
            <Link to="/team/leads/listings?view=rules" className="text-foreground underline underline-offset-4">
              showing rules
            </Link>.
          </p>
          <BookingControls pagesOn={loaderData.publicPagesOn} view={settings} onView={setSettings} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
