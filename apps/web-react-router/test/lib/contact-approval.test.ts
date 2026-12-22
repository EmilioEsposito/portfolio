import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ToolApprovalCard } from "../../app/sites/team/components/chat/tool-cards";

function review(numbers: string[] | undefined, update = false) {
  const pending = {
    toolCallId: "first",
    toolName: "quo_delete_task",
    args: { task_id: "TKexample" },
  };
  const contact = {
    toolCallId: "second",
    toolName: update ? "quo_update_contact" : "quo_create_contact",
    args: {
      ...(update ? {id: "CTExample"} : {}),
      company: "Sernia Capital LLC",
      first_name: "Example",
      last_name: "Reviewer",
      phone_numbers: numbers?.map(value => ({ value })),
    },
  };
  return renderToStaticMarkup(createElement(ToolApprovalCard, {
    pending,
    allPending: [pending, contact],
    conversationId: "review",
    onApprovalComplete() {},
    getToken: async () => null,
    apiBase: "/api/agent-conversations",
    isProcessing: false,
  }));
}

test("a collapsed internal contact shows its name, access warning and all numbers before batch approval", () => {
  const html = review(["+14125550101", "+14125550102"]);
  assert.match(html, /Example Reviewer/);
  assert.match(html, /Sernia Capital LLC/);
  assert.match(html, /gain access to Sernia AI by SMS/);
  assert.match(html, /\+14125550101[\s\S]*\+14125550102[\s\S]*Approve All/);
  assert.match(review([]), /No phone numbers included/);
});

test("a collapsed contact update shows the affected account and SMS access warning", () => {
  const html = review(["+14125550104"], true);
  assert.match(html, /CTExample/);
  assert.match(html, /Sernia Capital LLC/);
  assert.match(html, /gain access to Sernia AI by SMS/);
  assert.match(html, /\+14125550104[\s\S]*Approve All/);
  assert.match(review(undefined, true), /Verify the existing numbers in Quo/);
});
