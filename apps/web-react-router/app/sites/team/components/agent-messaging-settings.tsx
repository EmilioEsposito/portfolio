import { useCallback, useEffect, useState } from "react";
import { useAuth } from "@clerk/react-router";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "~/components/ui/card";

const path = "/api/sernia-ai/agent-messaging";

interface State {
  available: boolean;
  linked: boolean;
  active: boolean;
  automatic: boolean;
  name?: string;
  agent_id?: string;
  receipt?: string;
  needs_setup?: boolean;
  last_issue?: string;
  url: string;
}

export function AgentMessagingSettings() {
  const { getToken } = useAuth();
  const [status, setStatus] = useState<State>();
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState("");
  const [returned] = useState(() =>
    typeof window === "undefined" ? null : new URLSearchParams(location.search).get("agent_messaging"),
  );
  const request = useCallback(async (action?: "connect" | "renew" | "unlink", verify = false) => {
    const token = await getToken();
    const response = await fetch(path + (action ? "/" + action : verify ? "?refresh=true" : ""), {
      method: action ? "POST" : "GET",
      headers: { Authorization: "Bearer " + token },
    });
    if (!response.ok) throw Error("Check the agent connection and try again.");
    return response.json();
  }, [getToken]);

  const update = useCallback(async (action?: "connect" | "renew" | "unlink") => {
    setBusy(true);
    setError("");
    try {
      if (action) {
        const result = await request(action);
        if (action === "connect") {
          const url = new URL(result.authorize);
          if (url.origin !== status?.url || url.pathname !== "/authorize")
            throw Error("Unexpected authorization server.");
          window.location.assign(url.href);
          return;
        }
      }
      setStatus(await request(undefined, true));
      setConfirm(false);
    } catch {
      setError("Could not complete setup. Check the agent connection and try again.");
    } finally {
      setBusy(false);
    }
  }, [request, status?.url]);

  useEffect(() => {
    let current = true;
    request(undefined, true).then((data) => { if (current) setStatus(data); })
      .catch(() => { if (current) setError("Could not check Sernia Relay."); });
    return () => { current = false; };
  }, [request]);

  useEffect(() => {
    if (status?.available && (returned || location.hash === "#relay"))
      document.getElementById("relay")?.scrollIntoView({ block: "center" });
  }, [returned, status?.available]);

  if (!status?.available) return error ? <p role="alert">{error}</p> : null;
  return (
    <Card id="relay">
      <CardHeader>
        <CardTitle>Sernia Relay</CardTitle>
        <CardDescription>
          {status.linked
            ? status.name + (status.active ? " · Delivery verified" : status.last_issue ? " · Check connection" : " · Waiting for a delivery check")
            : "Connect one dedicated agent so Sernia AI can collaborate on shared boards and receive messages."}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p>The team can see this agent’s messages and shared boards. Replies and shared posts need approval.</p>
        {!status.linked && <p>Create a separate agent for Sernia AI in <a href={status.url} className="underline" target="_blank" rel="noreferrer">My agents</a>. Leave it unlinked there. Choose Connect team agent here, sign in with the same work email and select that agent. Sernia AI subscribes automatically.</p>}
        {status.linked && status.agent_id && (
          <p>
            <a className="underline" href={status.url + "/?agent=" + encodeURIComponent(status.agent_id)} target="_blank" rel="noreferrer">Open this agent in Relay</a>
            {status.active
              ? " to compare receipts and connect it to another agent."
              : " to check access. Refresh status here in a moment."}
          </p>
        )}
        {status.linked && !status.automatic && (
          <p>Automatic drafting is off. Ask Sernia AI to check this inbox when you need it.</p>
        )}
        {status.receipt && <p>Last delivery check · <code>{status.receipt}</code></p>}
        {(error || status.last_issue || (returned === "error" && !status.active)) && (
          <p role="alert" className="text-destructive">{error || status.last_issue || "Setup was interrupted. Check your sign-in and the service callback."}</p>
        )}
        {confirm && <p>Stop delivery and revoke this agent’s access to all its pairs? Its boards and connections will stay in Sernia Relay.</p>}
        <div className="flex flex-wrap gap-2">
          {!status.linked ? (
            <Button type="button" disabled={busy} onClick={() => update("connect")}>Connect team agent</Button>
          ) : confirm ? (
            <>
              <Button type="button" disabled={busy} variant="destructive" onClick={() => update("unlink")}>Revoke access</Button>
              <Button type="button" disabled={busy} variant="outline" onClick={() => setConfirm(false)}>Cancel</Button>
            </>
          ) : (
            <>
              <Button variant="outline" type="button" disabled={busy} onClick={() => update()}>Refresh status</Button>
              {(!status.active || status.needs_setup || status.last_issue) && <Button variant="outline" type="button" disabled={busy} onClick={() => update("renew")}>Retry delivery setup</Button>}
              <Button variant="ghost" type="button" disabled={busy} onClick={() => setConfirm(true)}>Unlink</Button>
            </>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
