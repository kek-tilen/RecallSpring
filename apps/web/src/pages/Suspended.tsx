import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { get, request } from "../api";
import { BrandMark } from "../components/BrandMark";
import { DeleteMyAccountRow } from "../components/DeleteForGood";
import { ExportRow } from "../components/ExportRow";
import { Contact, PolicyLinks, useOperatorInfo } from "../components/Privacy";
import { ErrorNote, Loading } from "../components/ui";
import { dateLabel } from "../format";
import { keys, useSession } from "../queries";
import type { SuspensionView } from "../types";
import "./Suspended.css";

/**
 * The only page a suspended learner sees, at every address (2026-12-20): why, whom to write to, a copy of their data
 * and deleting the account. The server refuses everything else (services/suspension.py).
 */
export function SuspendedPage() {
  const qc = useQueryClient();
  const username = useSession().data?.user.username;
  const operator = useOperatorInfo().data;
  const q = useQuery({
    queryKey: ["suspension"],
    queryFn: () => get<{ suspension: SuspensionView | null }>("/auth/suspension"),
    refetchInterval: 60_000,
  });
  const s = q.data?.suspension;
  const over = q.data?.suspension === null;
  useEffect(() => {
    if (over) void qc.invalidateQueries({ queryKey: keys.session }); // resumed meanwhile: the app opens by itself
  }, [over, qc]);
  const logout = useMutation({
    mutationFn: () => request<void>("/auth/logout", { method: "POST" }),
    onSettled: () => {
      qc.clear();
      window.location.replace("/login"); // nothing of the account stays in this tab's memory
    },
  });
  return (
    <main className="suspended-page">
      <div className="suspended">
        <header className="suspended-top">
          <span className="suspended-brand">
            <BrandMark size={26} /> RecallSpring
          </span>
          <span className="small muted suspended-name">{username}</span>
          <button type="button" className="btn small" disabled={logout.isPending} onClick={() => logout.mutate()}>
            Sign out
          </button>
        </header>
        <h1>Your account is suspended</h1>
        {q.isPending ? (
          <Loading />
        ) : q.error ? (
          <ErrorNote error={q.error} />
        ) : (
          s && (
            <>
              <p className="suspended-lead">
                Since {dateLabel(s.since)}. Nothing was deleted, but you cannot study here until the operator of this RecallSpring resumes it.
              </p>
              {s.delete_at && (
                <p className="notice warn">
                  <strong>The account will be deleted on {dateLabel(s.delete_at)}</strong>, with everything in it. Export what you want to keep before that day.
                </p>
              )}
              <section aria-labelledby="suspended-why">
                <h2 id="suspended-why">Why</h2>
                <p className="suspended-ground">{s.ground_text}</p>
                <p className="suspended-reason">{s.reason}</p>
                <p className="small muted">A person decided this, not a program.</p>
              </section>
              <section aria-labelledby="suspended-disagree">
                <h2 id="suspended-disagree">If you do not agree</h2>
                <p className="suspended-contact">
                  {operator?.named ? (
                    <>
                      Write to {operator.name}, who runs this RecallSpring, and say why: <Contact o={operator} />.
                    </>
                  ) : (
                    "Write to the person who runs this RecallSpring, and say why."
                  )}{" "}
                  You can also take it to a court.
                </p>
              </section>
            </>
          )
        )}
        <section aria-labelledby="suspended-data">
          <h2 id="suspended-data">Your data</h2>
          <div className="settings-rows suspended-rows">
            <ExportRow leaving />
            <DeleteMyAccountRow leaving />
          </div>
        </section>
        {operator && (
          <p className="tiny muted">
            <PolicyLinks o={operator} />
          </p>
        )}
      </div>
    </main>
  );
}
