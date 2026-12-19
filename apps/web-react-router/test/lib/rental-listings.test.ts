import assert from "node:assert/strict";
import test from "node:test";

import {
  type Change,
  type RentalListing,
  MAX_DESCRIPTION_LENGTH,
  characterCount,
  cleanRules,
  cleanListing,
  describeChange,
  describeHistory,
  isOffMarket,
  localToday,
  newListing,
  offMarketDateForToggle,
  problemsFrom,
  sameRules,
  sameListing,
  zillowHref,
  cancellationQuestion,
  cancellationsFrom,
  listingSaveBody,
} from "../../app/sites/team/lib/rental-listings.ts";

const unit = (patch: Partial<RentalListing> = {}): RentalListing => ({ ...newListing("12-A"), ...patch });

const change = (subject: string, snapshot: Record<string, unknown>): Change => ({
  subject,
  snapshot,
  changed_at: "2027-01-01T12:00:00Z",
  changed_by: "Pat Example",
  source: "rental units screen",
});

test("a unit is sent trimmed, without blank lines, with days in week order", () => {
  const cleaned = cleanListing(
    unit({
      address: "  12 Example St ",
      off_market_on: "",
      public_facts: [" Dishwasher ", "", "   "],
      internal_notes: ["", "Resident wants notice"],
      preferred_showing_times: [{ days: ["fri", "mon"], start: "16:00:00", end: "18:00" }],
    }),
  );
  assert.equal(cleaned.address, "12 Example St");
  assert.equal(cleaned.off_market_on, null);
  assert.deepEqual(cleaned.public_facts, ["Dishwasher"]);
  assert.deepEqual(cleaned.internal_notes, ["Resident wants notice"]);
  assert.deepEqual(cleaned.preferred_showing_times, [{ days: ["mon", "fri"], start: "16:00", end: "18:00" }]);
});

test("an edit that only adds blank lines or changes time format is not a change", () => {
  const saved = unit({
    public_facts: ["Dishwasher"],
    preferred_showing_times: [{ days: ["mon"], start: "16:00:00", end: "18:00:00" }],
  });
  const edited = unit({
    public_facts: ["Dishwasher", ""],
    preferred_showing_times: [{ days: ["mon"], start: "16:00", end: "18:00" }],
  });
  assert.ok(sameListing(saved, edited));
  assert.ok(!sameListing(saved, unit({ ...saved, asking_rent: 1500 })));
});

test("blackout dates are sent sorted, once each", () => {
  const rules = {
    timezone: "America/New_York",
    earliest_start: "09:00:00",
    latest_start: "18:00:00",
    blackout_dates: ["2027-07-04", "2027-01-01", "2027-07-04", ""],
    showing_notice_hours: 24,
  };
  assert.deepEqual(cleanRules(rules).blackout_dates, ["2027-01-01", "2027-07-04"]);
  assert.ok(sameRules(rules, { ...rules, earliest_start: "09:00", blackout_dates: ["2027-01-01", "2027-07-04"] }));
});

test("a unit is off the market from its off-market date on, not before", () => {
  assert.equal(isOffMarket(unit(), "2027-06-01"), false);
  assert.equal(isOffMarket(unit({ off_market_on: "2027-06-15" }), "2027-06-01"), false);
  assert.equal(isOffMarket(unit({ off_market_on: "2027-06-15" }), "2027-06-15"), true);
});

test("today follows the showing rules across midnight and daylight saving time", () => {
  const now = new Date("2027-06-01T04:30:00Z");
  assert.equal(localToday("America/New_York", now), "2027-06-01");
  assert.equal(localToday("America/Los_Angeles", now), "2027-05-31");
  assert.equal(localToday("America/New_York", new Date("2027-01-01T04:30:00Z")), "2026-12-31");
});

test("switching off takes effect today and switching on clears the saved date", () => {
  const today = "2027-06-01";
  const active = unit();
  const inactive = unit({ off_market_on: "2027-05-12" });
  assert.equal(offMarketDateForToggle(active, false, today), today);
  assert.equal(offMarketDateForToggle(inactive, true, today), null);
  assert.equal(offMarketDateForToggle(inactive, false, today), "2027-05-12");
  assert.equal(offMarketDateForToggle(active, true, today), null);
});

test("a scheduled listing can be taken off market now or toggled back without losing its date", () => {
  const today = "2027-06-01";
  const scheduled = unit({ off_market_on: "2027-06-15" });
  assert.equal(offMarketDateForToggle(scheduled, false, today), today);
  assert.equal(offMarketDateForToggle(scheduled, true, today), scheduled.off_market_on);
  assert.equal(offMarketDateForToggle(scheduled, true, "2027-06-15"), null);
});

test("the server's reasons for refusing a save become lines to show", () => {
  const checks = problemsFrom(422, {
    detail: { message: "Not saved.", problems: ["unit 12-A internal note 'Door code': mentions an access code"] },
  });
  assert.deepEqual(checks, {
    message: "Not saved.",
    problems: ["unit 12-A internal note 'Door code': mentions an access code"],
  });

  const types = problemsFrom(422, {
    detail: [{ loc: ["body", "unit", "asking_rent"], msg: "Input should be a valid integer" }],
  });
  assert.deepEqual(types.problems, ["asking_rent: Input should be a valid integer"]);

  assert.deepEqual(problemsFrom(404, { detail: "No unit named '12-B'." }), {
    message: "No unit named '12-B'.",
    problems: [],
  });
  assert.match(problemsFrom(401, null).message, /signed out/);
  assert.match(problemsFrom(500, null).message, /500/);
});

test("a change is described field by field against the one before it", () => {
  const before = { asking_rent: 1500, off_market_on: null, public_facts: ["Dishwasher"], virtual_tours_allowed: false };
  const after = {
    asking_rent: 1550,
    off_market_on: "2027-06-15",
    public_facts: ["Dishwasher", "Washer and dryer"],
    virtual_tours_allowed: true,
  };
  assert.deepEqual(describeChange(after, before), [
    "Asking rent: 1500 → 1550",
    "Off market starting Jun 15, 2027",
    "Public facts: added “Washer and dryer”",
    "Virtual tours allowed: no → yes",
  ]);
  assert.deepEqual(describeChange({ off_market_on: null }, { off_market_on: "2027-06-15" }), [
    "Active (removed off-market date of Jun 15, 2027)",
  ]);
  assert.deepEqual(describeChange(before, null), ["Created"]);
  assert.deepEqual(describeChange(before, before), ["No change"]);
});

test("history compares each change with the previous one to the same subject", () => {
  const history = [
    change("12-A", { asking_rent: 1600 }),
    change("showing_rules", { blackout_dates: ["2027-07-04"] }),
    change("12-A", { asking_rent: 1500 }),
  ];
  const complete = describeHistory(history, true).map(({ lines }) => lines);
  assert.deepEqual(complete, [["Asking rent: 1500 → 1600"], ["First saved"], ["Created"]]);

  const cut = describeHistory(history, false).map(({ lines }) => lines);
  assert.deepEqual(cut[2], ["Earlier changes not shown"]);
});

test("a Zillow ad link is offered to open only when it is plain https on zillow.com", () => {
  assert.equal(
    zillowHref(" https://www.zillow.com/homedetails/x/1_zpid/ "),
    "https://www.zillow.com/homedetails/x/1_zpid/",
  );
  assert.equal(zillowHref("https://zillow.com/rental-manager/x"), "https://zillow.com/rental-manager/x");
  for (const value of [
    "",
    "zillow.com/homedetails/x",
    "http://www.zillow.com/x",
    "https://zillow.com.example.com/x",
    "https://notzillow.com/x",
    "https://user@www.zillow.com/x",
    "https://www.zillow.com:8443/x",
    "javascript:alert(1)",
  ]) {
    assert.equal(zillowHref(value), null, value);
  }
});

test("the Zillow ad links are trimmed and named in history", () => {
  const edited = unit({ zillow_listing_url_public_view: "  https://www.zillow.com/x  " });
  assert.equal(cleanListing(edited).zillow_listing_url_public_view, "https://www.zillow.com/x");
  assert.deepEqual(
    describeChange(
      { ...newListing("12-A"), zillow_listing_url_public_view: "https://www.zillow.com/x" },
      { ...newListing("12-A") },
    ),
    ["Zillow ad (public): none → https://www.zillow.com/x"],
  );
});

test("the listing description is trimmed at its ends and keeps its line breaks", () => {
  const ad = "Sunny one bedroom.\n\n- Dishwasher\n- Hardwood floors";
  assert.equal(cleanListing(unit({ listing_description: `\n  ${ad}  \n` })).listing_description, ad);
  assert.ok(sameListing(unit({ listing_description: ad }), unit({ listing_description: `${ad}\n` })));
  assert.ok(!sameListing(unit({ listing_description: ad }), unit({ listing_description: `${ad}.` })));
  assert.equal(newListing("12-B").listing_description, "");
});

test("the description is counted as the API counts it", () => {
  assert.equal(characterCount("Cats welcome 🐈"), 14);
  assert.equal(characterCount(""), 0);
  assert.equal(MAX_DESCRIPTION_LENGTH, 5000);
});

test("a description change is summed up in history, not shown whole", () => {
  const ad = "a".repeat(1200);
  const longer = `${ad} More.`;
  const listed = (text: string) => ({ ...newListing("12-A"), listing_description: text });
  assert.deepEqual(describeChange(listed(ad), listed("")), ["Listing description: added (1,200 characters)"]);
  assert.deepEqual(describeChange(listed(longer), listed(ad)), [
    "Listing description: changed (1,200 → 1,206 characters)",
  ]);
  assert.deepEqual(describeChange(listed(""), listed(ad)), ["Listing description: removed"]);
  // A snapshot saved before the field existed has none: that is no change.
  const { listing_description: _, ...older } = listed("");
  assert.deepEqual(describeChange(listed(""), older), ["No change"]);
});

test("an off-market date that cancels showings is asked about with the counts", () => {
  const body = {
    detail: {
      code: "cancels_showings",
      message: "Not saved. This cancels 2 showings and texts 3 people. Confirm to save.",
      problems: [],
      showings: 2,
      people: 4,
      people_texted: 3,
    },
  };
  assert.deepEqual(cancellationsFrom(body), { showings: 2, people: 4, people_texted: 3 });
  assert.equal(cancellationQuestion({ showings: 2, people: 4, people_texted: 3 }), "This cancels 2 showings and texts 3 people. Save?");
  assert.equal(cancellationQuestion({ showings: 1, people: 1, people_texted: 1 }), "This cancels 1 showing and texts 1 person. Save?");
  // Any other refusal is not a question.
  assert.equal(cancellationsFrom({ detail: { message: "Not saved.", problems: ["Someone changed this"] } }), null);
  assert.equal(cancellationsFrom({ detail: "Nope" }), null);
  assert.equal(cancellationsFrom(null), null);
});

test("a save carries the counts the person agreed to, and only then", () => {
  const listing = { unit: "320-03" } as unknown as Parameters<typeof listingSaveBody>[0];
  const agreed = { showings: 2, people: 4, people_texted: 3 };
  assert.deepEqual(listingSaveBody(listing, null, null), { listing });
  assert.deepEqual(listingSaveBody(listing, listing, null), { listing, based_on: listing });
  assert.deepEqual(listingSaveBody(listing, listing, agreed), {
    listing,
    based_on: listing,
    confirm_cancellations: { showings: 2, people: 4, people_texted: 3 },
  });
});

test("lead archiving is explicit on a listing update and survives a cancellation retry", () => {
  const original = unit();
  const next = unit({ off_market_on: "2027-01-02" });
  const agreed = { showings: 1, people: 1, people_texted: 1 };
  assert.equal(listingSaveBody(next, original, null, true).archive_leads, true);
  assert.deepEqual(listingSaveBody(next, original, agreed, true), {
    listing: next, based_on: original, confirm_cancellations: agreed, archive_leads: true,
  });
  assert.ok(!("archive_leads" in listingSaveBody(next, original, agreed, false)));
  assert.ok(!("archive_leads" in listingSaveBody(next, null, null, true)));
});
