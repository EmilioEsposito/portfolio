/** Client-only fixture. Mounts real staff screens in a browser without a session or network. */
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";
import RentalUnits from "~/sites/team/routes/leads/listings";
import Handbook from "~/sites/team/routes/leads/overview";
import { ShowingsSection } from "~/sites/team/components/showing-bookings/ShowingsSection";
import { newListing } from "~/sites/team/lib/rental-listings";

const listings = ["900-01", "900-02", "902-03"].map((unit, i) => ({
  ...newListing(unit),
  address: (i === 2 ? "902" : "900") + " Example Ave",
  asking_rent: 1450 + i * 25,
  show_with: {},
  resident_policy: { mode: "normal" },
}));
const booked = {
  unit: "900-01",
  id: 42,
  meeting: "900 Example Ave",
  starts_at: "2027-04-14T18:00:00Z",
  host_id: 1,
  host_name: "Jane Doe",
  attendees: 1,
  capacity: 4,
  started: false,
  units: { "900-01": "sent", "900-02": "attention" } as Record<string, string>,
  people: [
    {
      id: 1,
      name: "Alex Parker",
      mobile: "412-555-0117",
      email: "alex@example.com",
      texts_accepted: true,
      source: "page",
      requested_units: ["900-01"],
      attendance: "unknown",
    },
  ],
};
const times = {
  timezone: "America/New_York",
  agents: [{ agent_id: 1, name: "Jane Doe", status: "read", problem: null, connection_email: "jane@example.com" }],
  units: listings.map((item) => ({
    ...item,
    notice_hours: 24,
    offers: [
      {
        start: item.unit === "902-03" ? "2027-04-15T18:00:00Z" : booked.starts_at,
        host_id: 1,
        host_name: "Jane Doe",
        kind: item.unit === "902-03" ? "new" : "join",
        preferred: false,
        places_left: 3,
        meeting: item.unit === "902-03" ? item.address : booked.meeting,
        also_available: item.unit === "900-01" ? ["900-02", "902-03"] : [],
      },
    ],
  })),
};
window.fetch = async (input, init) => {
  const path = String(input);
  const body = init?.body ? JSON.parse(String(init.body)) : {};
  if (path === "/api/rental-listings")
    return Response.json({
      listings,
      showing_rules: {
        earliest_start: "09:00",
        latest_start: "18:00",
        timezone: times.timezone,
        showing_notice_hours: 24,
        blackout_dates: [],
      },
    });
  if (path.endsWith("/history")) return Response.json([]);
  if (init?.method === "PUT") {
    const index = listings.findIndex((item) => item.unit === body.listing.unit);
    if (index >= 0) listings[index] = body.listing;
    return Response.json(body.listing);
  }
  if (path.endsWith("/showings")) return Response.json({ booked: [booked], open_times: times });
  if (path.endsWith("/42/units")) {
    if (body.action === "request") booked.people[0].requested_units.push(body.unit);
    else if (body.action === "remove") delete booked.units[body.unit];
    else booked.units[body.unit] = body.action === "resolve" ? "resolved" : "pending";
    return Response.json({ message: "Saved" });
  }
  throw new Error("Unexpected request to " + path);
};
const router = createBrowserRouter([
  { path: "/team/leads/listings", element: <RentalUnits /> },
  { path: "/team/leads/bookings", element: <ShowingsSection settings={null} onChanged={() => {}} /> },
  { path: "/team/leads/overview", element: <Handbook /> },
]);
createRoot(document.getElementById("app")!).render(
  <>
    <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-100 p-3 text-sm text-slate-900">
      <strong>Practice data · No messages sent</strong>
      <nav className="flex gap-4 underline underline-offset-4">
        <a href="/team/leads/listings">Units</a>
        <a href="/team/leads/bookings">Bookings</a>
        <a href="/team/leads/overview">Handbook</a>
      </nav>
    </div>
    <RouterProvider router={router} />
  </>,
);
