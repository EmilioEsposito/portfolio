import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { act, createElement, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { processMessage } from "../../app/sites/team/components/chat/process-message";
import {
  convertAllPendingFromApi,
  ToolApprovalCard,
  ToolResultCard,
} from "../../app/sites/team/components/chat/tool-cards";

// A model can write arguments that are not valid JSON. Every card then shows
// their stored text, character for character.
const STORED = [
  '{"message": "Unit \\q is ready"}',
  '{"question": "May I bring\\n <b>two</b> cats &amp; a',
  // Longer than the preview of a collapsed box.
  `{"body": "${"Your tour is\n  confirmed. ".repeat(20)}`,
];

/** The card in the two ways the chat gets a waiting call: from the pending list, then from the message. */
function pendingCards(toolName: string, stored: string) {
  return [stored, { INVALID_JSON: stored }].map((args) => {
    const allPending = convertAllPendingFromApi([{ tool_call_id: "call", tool_name: toolName, args }]);
    const html = renderToStaticMarkup(
      createElement(ToolApprovalCard, {
        pending: allPending[0],
        allPending,
        conversationId: "unreadable",
        onApprovalComplete() {},
        getToken: async () => null,
        apiBase: "/api/sernia-ai",
        isProcessing: false,
      }),
    );
    return new JSDOM(html).window.document;
  });
}

for (const toolName of [
  "send_sms",
  "send_email",
  "send_lead_reply",
  "lead_needs_a_person",
  "agent_share",
  "quo_create_contact",
  "quo_update_contact",
  "workspace_write",
]) {
  test(`a waiting ${toolName} card shows unreadable arguments as stored`, () => {
    for (const stored of STORED) {
      for (const page of pendingCards(toolName, stored)) {
        assert.deepEqual([...page.querySelectorAll("pre")].map((pre) => pre.textContent), [stored]);
        // Nothing the card would otherwise read out of the arguments.
        assert.doesNotMatch(
          page.body.textContent ?? "",
          /INVALID_JSON|undefined|board|wake|reply requested|phone numbers|Company/i,
        );
      }
    }
  });
}

test("a finished card shows unreadable arguments as stored once opened", async () => {
  const { window } = new JSDOM("<div id='app'></div>");
  Object.assign(globalThis, { window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const root = createRoot(window.document.getElementById("app")!);
  const show = (card: ReactElement) => act(async () => root.render(card));
  const press = (button: Element) => act(async () => (button as HTMLElement).click());

  for (const [index, stored] of STORED.entries()) {
    const [segment] = processMessage({
      parts: [
        {
          type: "tool-agent_share",
          toolCallId: "call",
          state: "output-denied",
          input: { INVALID_JSON: stored },
        },
      ],
    }).segments;
    assert.ok(segment.type === "tool");
    await show(createElement(ToolResultCard, { key: index, ...segment }));
    await press(window.document.querySelector("button")!);
    const input = [...window.document.querySelectorAll("button")].find((button) => /Input/.test(button.textContent!))!;
    await press(input);
    assert.equal(input.nextElementSibling?.textContent, stored);
  }
  await act(async () => root.unmount());
});
