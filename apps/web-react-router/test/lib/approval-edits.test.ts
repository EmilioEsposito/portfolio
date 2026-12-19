import assert from "node:assert/strict";
import test from "node:test";
import {
  htmlFromArgs,
  messageFromArgs,
  overrideArgs,
} from "../../app/sites/team/lib/approval-edits";

const textMessage = { phone_number: "+15555550123", message: "On my way." };
const plainEmail = { to: ["pat@example.com"], subject: "Keys", body: "Hi Pat", body_html: "" };
const htmlEmail = {
  to: ["pat@example.com"],
  subject: "Keys",
  body: "Hi Pat",
  body_html: "<p>Hi <b>Pat</b></p>",
};

test("the card finds the message whichever argument holds it", () => {
  assert.deepEqual(messageFromArgs(textMessage), { key: "message", value: "On my way." });
  assert.deepEqual(messageFromArgs(plainEmail), { key: "body", value: "Hi Pat" });
  assert.deepEqual(messageFromArgs({ task_id: "t1" }), { key: "", value: "" });
  assert.deepEqual(messageFromArgs(null), { key: "", value: "" });
});

test("only an email with an HTML body is shown as HTML", () => {
  assert.equal(htmlFromArgs(htmlEmail), "<p>Hi <b>Pat</b></p>");
  assert.equal(htmlFromArgs(plainEmail), "");
  assert.equal(htmlFromArgs({ ...plainEmail, body_html: "  \n" }), "");
  assert.equal(htmlFromArgs({ ...plainEmail, body_html: null }), "");
  assert.equal(htmlFromArgs(textMessage), "");
});

test("an untouched draft is approved as written", () => {
  for (const args of [textMessage, plainEmail, htmlEmail]) {
    assert.equal(overrideArgs(args, {}), undefined);
  }
  assert.equal(overrideArgs(textMessage, { editedBody: "On my way." }), undefined);
  assert.equal(overrideArgs(textMessage, { editedBody: "" }), undefined);
});

test("an edited text message or plain email replaces the one argument that holds it", () => {
  assert.deepEqual(overrideArgs(textMessage, { editedBody: "Running late." }), {
    message: "Running late.",
  });
  assert.deepEqual(overrideArgs(plainEmail, { editedBody: "Hello Pat" }), { body: "Hello Pat" });
});

test("an edited HTML email replaces the HTML its recipients read, and the text with it", () => {
  assert.deepEqual(
    overrideArgs(htmlEmail, { editedHtml: "<p>Hello <b>Pat</b></p>", editedBody: "Hello Pat" }),
    { body_html: "<p>Hello <b>Pat</b></p>", body: "Hello Pat" },
  );
});

test("a text-only change to an HTML email changes nothing, because the old HTML would still be sent", () => {
  assert.equal(overrideArgs(htmlEmail, { editedBody: "Hello Pat" }), undefined);
});
