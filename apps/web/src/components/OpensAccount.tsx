import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, request } from "../api";
import { dateLabel, relativeDay } from "../format";
import { keys, useConnector } from "../queries";
import type { SignInView } from "../types";
import { signInKey } from "./SignInRows";
import { ErrorNote, Loading } from "./ui";

/**
 * What else opens the account, with a button to remove what the learner does not know: after a new password by email and
 * after two-step sign-in was turned on (ADR-016 §1). Assistants' tokens never ask for the second step.
 */
export function OpensAccount({ lead, none }: { lead: string; none: string }) {
  const qc = useQueryClient();
  const signIn = useQuery({ queryKey: signInKey, queryFn: () => get<SignInView>("/auth/passkeys") });
  const connector = useConnector();
  const [failed, setFailed] = useState<Error | null>(null);
  const remove = useMutation({
    mutationFn: async (what: { kind: "passkey" | "token"; id: string }) => {
      if (what.kind === "passkey") qc.setQueryData(signInKey, await request<SignInView>(`/auth/passkeys/${what.id}`, { method: "DELETE" }));
      else {
        await request(`/settings/connector/tokens/${what.id}/revoke`, { method: "POST", json: {} });
        await qc.invalidateQueries({ queryKey: keys.connector });
      }
    },
    onMutate: () => setFailed(null),
    onError: (e) => setFailed(e),
  });
  if (signIn.isPending || connector.isPending) return <Loading />;
  const unread = signIn.error ?? connector.error;
  if (unread) {
    return (
      <>
        <ErrorNote error={unread} />
        <p className="small">Look through your passkeys and tokens later, in Settings.</p>
      </>
    );
  }
  const items = [
    ...(signIn.data?.passkeys ?? []).map((p) => ({
      kind: "passkey" as const,
      id: p.id,
      name: p.name,
      about: `Passkey · added ${dateLabel(p.created_at)} · ${p.last_used_at ? `last used ${relativeDay(p.last_used_at)}` : "not used yet"}`,
    })),
    ...(connector.data?.tokens ?? [])
      .filter((t) => !t.revoked_at)
      .map((t) => ({
        kind: "token" as const,
        id: t.id,
        name: t.label,
        about: `Assistant's token · made ${dateLabel(t.created_at)} · ${t.last_used_at ? `last used ${relativeDay(t.last_used_at)}` : "not used yet"}`,
      })),
  ];
  return (
    <>
      <p className="small" style={{ margin: 0 }}>
        {items.length > 0 ? lead : none}
      </p>
      {items.length > 0 && (
        <ul className="passkey-list" aria-label="What still opens your account">
          {items.map((x) => (
            <li key={x.id}>
              <div className="settings-row">
                <span>
                  <b className="small" style={{ fontWeight: 500, overflowWrap: "anywhere" }}>
                    {x.name}
                  </b>
                  <span className="tiny muted">{x.about}</span>
                </span>
                <button type="button" className="btn small" aria-label={`Remove ${x.name}`} disabled={remove.isPending} onClick={() => remove.mutate({ kind: x.kind, id: x.id })}>
                  Remove
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {failed && <ErrorNote error={failed} />}
    </>
  );
}
