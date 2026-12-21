import { useEffect, useRef, useState } from "react";
import {
  abandonPreconfirmationProposal,
  ApiError,
  createPreconfirmationProposal,
  createPreconfirmationTitanSignRequest,
  getInventoryItems,
  getPreconfirmationRevision,
  issuePreconfirmationProposal,
  preconfirmationIssuedPdfUrl,
  preconfirmationPreviewUrl,
  type PreconfirmationProposal,
  type PreconfirmationScope,
} from "../../api";

type Revision = Awaited<ReturnType<typeof getPreconfirmationRevision>>;
const states: Record<PreconfirmationProposal["state"], string> = {
  active: "En préparation",
  issued: "Contrat révisé émis — signature requise",
  applied: "Appliquée",
  abandoned: "Abandonnée",
  replaced: "Remplacée",
};

async function operationStorageKey(dossier: string, payload: string): Promise<string | null> {
  if (!globalThis.crypto?.subtle) return null;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload));
  return `preconfirmation:${dossier}:${Array.from(new Uint8Array(digest)).join(".")}`;
}

function readOperation(key: string | null): string | null {
  try {
    return key ? sessionStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function keepOperation(key: string | null, id: string | null) {
  if (!key) return;
  try {
    if (id) sessionStorage.setItem(key, id);
    else sessionStorage.removeItem(key);
  } catch {
    // The in-memory key remains available when storage is disabled.
  }
}


export function PreconfirmationRevisionPanel({
  scope,
  dossierId,
  refreshKey = 0,
  onSignatureTargetChanged,
  onRevisionApplied,
}: {
  scope: PreconfirmationScope;
  dossierId: string;
  refreshKey?: number;
  onSignatureTargetChanged?: () => void;
  onRevisionApplied?: () => void;
}) {
  const [data, setData] = useState<Revision | null>(null);
  const [opened, setOpened] = useState(false);
  const [quantities, setQuantities] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [catalog, setCatalog] = useState<{ item_id: string; name: string }[]>([]);
  const [catalogOpened, setCatalogOpened] = useState(false);
  const [added, setAdded] = useState<Revision["lines"]>([]);
  const [busy, setBusy] = useState(false);
  const [statusMessage, setStatusMessage] = useState("");
  const pending = useRef<{ key: string; id: string } | null>(null);
  const sending = useRef(false);
  const notifiedAppliedIds = useRef<Set<string>>(new Set());
  const active = data?.proposals.find(
    (proposal) => proposal.state === "active" || proposal.state === "issued",
  );
  const stale = !!active && active.previous_document_id !== data?.previous_document_id;
  const editable = !!data?.eligible && !stale;
  const lines = [...(data?.lines ?? []), ...added];

  useEffect(() => {
    const controller = new AbortController();
    void getPreconfirmationRevision(scope, dossierId, controller.signal).then(
      (result) => {
        if (controller.signal.aborted) return;
        setData(result);
        setLoadError("");
        const newlyApplied = result.proposals.find(
          (proposal) =>
            proposal.state === "applied" && !notifiedAppliedIds.current.has(proposal.id),
        );
        if (newlyApplied) {
          const hadPriorLoad = data !== null;
          notifiedAppliedIds.current.add(newlyApplied.id);
          if (hadPriorLoad) onRevisionApplied?.();
        }
      },
      (err) => {
        if (controller.signal.aborted || (err instanceof ApiError && err.status === 404)) return;
        setLoadError("Impossible de charger les propositions de révision.");
      },
    );
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, dossierId, reload, refreshKey]);

  function open() {
    if (!data) return;
    const known = new Set(data.lines.map((line) => line.item_id));
    const newLines = (active?.proposed_terms?.lines ?? [])
      .filter((line) => !known.has(line.item_id))
      .map((line) => ({ ...line, quantity: 0 }));
    setAdded(newLines);
    setQuantities(Object.fromEntries([...data.lines, ...newLines].map((line) => [
      line.item_id,
      String(active ? active.requested_lines[line.item_id] ?? 0 : line.quantity),
    ])));
    setOpened(true);
  }

  async function loadCatalog() {
    try {
      const items = await getInventoryItems();
      setCatalog(items.filter((item) => item.kind !== "material_pack"
        && item.is_active !== false && !item.is_deleted)
        .map((item) => ({ item_id: item.id, name: item.name })));
      setCatalogOpened(true);
    } catch {
      setError("Impossible de charger le catalogue des articles.");
    }
  }

  async function refresh() {
    const result = await getPreconfirmationRevision(scope, dossierId);
    setData(result);
    return result;
  }

  async function submit(abandon: boolean) {
    if (sending.current || !reason.trim()) return;
    if (abandon ? !active : !editable || !data?.previous_document_id) return;
    sending.current = true;
    setBusy(true);
    setError("");
    setStatusMessage("");
    let replayKey: string | null = null;
    try {
      if (abandon && active) {
        await abandonPreconfirmationProposal(scope, dossierId, active.id, reason.trim());
        onSignatureTargetChanged?.();
      } else if (!abandon && data?.previous_document_id) {
        const requested = lines.map(({ item_id }) => ({
          item_id,
          quantity: Number(quantities[item_id]),
        })).filter((line) => line.quantity > 0);
        const payload = {
          lines: requested, reason: reason.trim(), previous_document_id: data.previous_document_id,
          replaces_id: active?.id,
        };
        const key = JSON.stringify(payload);
        replayKey = await operationStorageKey(`${scope}:${dossierId}`, key);
        if (pending.current?.key !== key) {
          pending.current = { key, id: readOperation(replayKey) ?? crypto.randomUUID() };
        }
        keepOperation(replayKey, pending.current.id);
        await createPreconfirmationProposal(scope, dossierId, {
          ...payload, operation_id: pending.current.id,
        });
      }
      if (abandon && !data?.eligible) {
        setData(null);
        setReload((value) => value + 1);
      } else {
        await refresh();
      }
      keepOperation(replayKey, null);
      pending.current = null;
      setReason("");
      setOpened(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossible d’enregistrer la proposition.");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  async function handleIssue(proposalId: string) {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    setError("");
    setStatusMessage("");
    try {
      await issuePreconfirmationProposal(scope, dossierId, proposalId);
      await refresh();
      setStatusMessage("Contrat définitif révisé émis. Lancez la demande TitanSign pour recueillir les signatures.");
      onSignatureTargetChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossible d’émettre le contrat définitif.");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  async function handleCreateTitanSignRequest(proposalId: string) {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    setError("");
    setStatusMessage("");
    try {
      const req = await createPreconfirmationTitanSignRequest(scope, dossierId, proposalId);
      await refresh();
      setStatusMessage(`Demande TitanSign créée (${req.state}). Procédez aux signatures dans le panneau ci-dessus.`);
      onSignatureTargetChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossible de créer la demande TitanSign.");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  if (loadError) {
    return <p role="alert">{loadError}{" "}
      <button type="button" onClick={() => setReload((value) => value + 1)}>Réessayer</button>
    </p>;
  }
  if (!data || (!data.eligible && !data.proposals.length)) return null;
  return (
    <section className="mt-4 rounded-xl border border-slate-200 p-4" data-testid="preconfirmation-revision-panel">
      {(data.eligible || active) && !opened && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className="font-semibold text-indigo-700" onClick={open}>
            {editable ? "Réviser le contrat" : "Résoudre la proposition"}
          </button>
          <button
            type="button"
            className="text-xs text-slate-600 underline"
            onClick={() => setReload((value) => value + 1)}
            disabled={busy}
          >
            Actualiser le statut
          </button>
        </div>
      )}
      {opened && (editable || active) && (
        <form onSubmit={(event) => { event.preventDefault(); void submit(false); }} className="space-y-3">
          <p className="text-sm">Préparer une proposition de révision. Le contrat signé reste applicable tant que le nouveau contrat n’est pas signé et appliqué.</p>
          {editable && lines.map((line) => (
            <label key={line.item_id} className="flex items-center justify-between gap-2">
              <span>{line.name} · quantité signée {line.quantity}</span>
              <input
                type="number" min={0} max={2147483647} step={1} required
                value={quantities[line.item_id] ?? ""}
                onChange={(event) => {
                  const quantity = event.target.value;
                  setQuantities((current) => ({ ...current, [line.item_id]: quantity }));
                }}
                className="w-24 rounded border px-2 py-1"
                disabled={busy}
              />
            </label>
          ))}
          {editable && (
            catalogOpened ? (
              <label>Ajouter un article
                <select value="" onChange={(event) => {
                  const item = catalog.find((row) => row.item_id === event.target.value);
                  if (!item) return;
                  setAdded((current) => [...current, { ...item, quantity: 0 }]);
                  setQuantities((current) => ({ ...current, [item.item_id]: "1" }));
                }}>
                  <option value="">Sélectionner un article</option>
                  {catalog.filter((item) => !lines.some((line) => line.item_id === item.item_id))
                    .map((item) => <option key={item.item_id} value={item.item_id}>{item.name}</option>)}
                </select>
              </label>
            ) : <button type="button" onClick={() => void loadCatalog()}>Ajouter un article</button>
          )}
          {stale && <p>Le contrat de référence a changé. Abandonnez la proposition pour débloquer le dossier.</p>}
          <label className="block">
            Motif
            <textarea required maxLength={1000} className="block w-full rounded border p-2"
              value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} />
          </label>
          <div className="flex flex-wrap gap-4">
            {editable && <button type="submit" disabled={busy} className="font-semibold text-indigo-700">
              {active ? "Remplacer la proposition" : "Enregistrer la proposition"}
            </button>}
            {active && (
              <button type="button" disabled={busy || !reason.trim()} onClick={() => void submit(true)}>
                Abandonner la proposition
              </button>
            )}
            <button type="button" disabled={busy} onClick={() => setOpened(false)}>Fermer</button>
          </div>
          {error && <p role="alert" className="text-red-700">{error}</p>}
        </form>
      )}
      {!opened && error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
      {statusMessage && <p role="status" className="mt-2 text-sm text-emerald-700">{statusMessage}</p>}
      {data.proposals.length > 0 && (
        <ul aria-label="Historique des propositions" className="mt-3 space-y-2 text-sm">
          {data.proposals.map((proposal) => (
            <li key={proposal.id} className="rounded-lg border border-slate-100 bg-slate-50 p-3">
              <div className="font-medium">
                {states[proposal.state]} · {proposal.reason}
              </div>
              {proposal.proposed_terms?.total_amount && (
                <dl className="mt-1">
                  <dt>Total avant → proposé</dt>
                  <dd>{proposal.previous_terms?.total_amount} → {proposal.proposed_terms.total_amount} Ar</dd>
                  <dt>Acompte avant → proposé</dt>
                  <dd>{proposal.previous_terms?.required_deposit_amount} → {proposal.proposed_terms.required_deposit_amount} Ar</dd>
                </dl>
              )}
              <div className="mt-2 flex flex-wrap items-center gap-3">
                {proposal.has_preview && (
                  <a
                    className="text-slate-700 underline"
                    href={preconfirmationPreviewUrl(scope, dossierId, proposal.id)}
                  >
                    Télécharger le projet PDF
                  </a>
                )}
                {proposal.state === "active" && !stale && data.eligible && (
                  <button
                    type="button"
                    disabled={busy}
                    className="rounded bg-indigo-600 px-3 py-1 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                    onClick={() => void handleIssue(proposal.id)}
                  >
                    Émettre le contrat définitif
                  </button>
                )}
                {proposal.issuance && (
                  <>
                    <a
                      className="font-semibold text-indigo-700 underline"
                      href={preconfirmationIssuedPdfUrl(scope, dossierId, proposal.id)}
                    >
                      Télécharger le contrat révisé (PDF)
                    </a>
                    <span className="font-mono text-xs text-slate-600" title={proposal.issuance.pdf_sha256}>
                      SHA-256 : {proposal.issuance.pdf_sha256.slice(0, 12)}…
                    </span>
                  </>
                )}
                {proposal.state === "issued" && !stale && data.titansign_enabled && !proposal.issuance?.titansign_request && (
                  <button
                    type="button"
                    disabled={busy}
                    className="rounded bg-emerald-600 px-3 py-1 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                    onClick={() => void handleCreateTitanSignRequest(proposal.id)}
                  >
                    Créer la demande TitanSign
                  </button>
                )}
                {proposal.state === "issued" && proposal.issuance?.titansign_request && (
                  <span className="text-xs font-medium text-amber-700">
                    Demande TitanSign : {proposal.issuance.titansign_request.state}
                  </span>
                )}
                {proposal.application && (
                  <span className="text-xs font-semibold text-emerald-700" title={proposal.application.signed_pdf_sha256}>
                    Signé et appliqué ({proposal.application.provider}) · SHA-256 : {proposal.application.signed_pdf_sha256.slice(0, 12)}…
                  </span>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
