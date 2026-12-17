import { useEffect, useRef, useState } from 'react';
import {
  invitationDisplayState, invitationInput, validatedInvitationLink,
  type RemoteCapacity, type RemoteInvitationApi, type RemoteInvitationRow,
} from '../api/remoteInvitation';

const labels = {issued: 'En attente', revoked: 'Révoquée', redeemed: 'Utilisée', expired: 'Expirée', unknown: 'État indéterminé'};
interface Props {
  api: RemoteInvitationApi;
  requestId: string;
  customerName: string;
  canIssue: boolean;
  onChanged?: () => void | Promise<void>;
}

/** Mount with key=requestId. Raw invitation link stays in this component's memory only. */
export function RemoteInvitationPanel({api, requestId, customerName, canIssue, onChanged}: Props) {
  const [rows, setRows] = useState<RemoteInvitationRow[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [name, setName] = useState(customerName);
  const [capacity, setCapacity] = useState<RemoteCapacity>('client_signatory');
  const [contact, setContact] = useState('');
  const [seconds, setSeconds] = useState(3600);
  const [link, setLink] = useState<{value:string; id:string; expires:number} | null>(null);
  const active = useRef(false);
  const operation = useRef(false);
  const sequence = useRef(0);
  const [now, setNow] = useState(Date.now);
  async function refresh() {
    const version = ++sequence.current;
    setLoaded(false);
    try {
      if (!api.listRemoteInvitations) throw new Error('unavailable');
      const next = await api.listRemoteInvitations(requestId);
      if (active.current && version === sequence.current) {
        setRows(next); setLoaded(true);
        setLink(current => current && next.some(row => row.invitation_id === current.id && invitationDisplayState(row) === 'issued') ? current : null);
      }
    } catch {
      if (active.current && version === sequence.current) {
        setRows([]); setLink(null); setLoaded(false); setMessage('Invitations indisponibles ou accès refusé.');
      }
    }
  }
  useEffect(() => {
    active.current = true;
    void refresh();
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => { active.current = false; sequence.current++; window.clearInterval(timer); };
    // requestId is also a React key at the mounting boundary.
  }, [api, requestId]);
  useEffect(() => {
    if (link && (link.expires <= now || !canIssue)) setLink(null);
  }, [link, now, canIssue]);
  const live = rows.some(row => invitationDisplayState(row, now) === 'issued');
  const unknown = rows.some(row => invitationDisplayState(row, now) === 'unknown');
  async function issue() {
    if (operation.current || !canIssue || !loaded || live || unknown || !api.issueRemoteInvitation) return;
    operation.current = true; setBusy(true); setMessage(''); setLink(null);
    try {
      const input = invitationInput(name, capacity, contact, seconds);
      const issued = await api.issueRemoteInvitation(requestId, input);
      if (!active.current) return;
      const value = validatedInvitationLink(issued, requestId);
      setLink({value, id: issued.invitation_id, expires: Date.parse(issued.expires_at)});
      setMessage('Invitation créée en simulation isolée. Aucun SMS ni e-mail réel envoyé.');
    } catch {
      if (active.current) setMessage('Création non confirmée. Actualisez la liste avant toute nouvelle tentative.');
    } finally {
      if (active.current) {
        await refresh();
        try { await onChanged?.(); } catch { /* local status remains authoritative */ }
        if (active.current) setBusy(false);
      }
      operation.current = false;
    }
  }
  async function revoke(id: string) {
    if (operation.current || !loaded || !canIssue || !api.revokeRemoteInvitation) return;
    operation.current = true; setBusy(true); setMessage(''); setLink(null);
    try {
      const result = await api.revokeRemoteInvitation(requestId, id);
      if (result.invitation_id !== id || !['revoked', 'expired'].includes(result.state)) throw new Error('unexpected');
      if (active.current) setMessage('Invitation fermée.');
    } catch {
      if (active.current) setMessage('Fermeture non confirmée. Vérifiez la liste.');
    } finally {
      if (active.current) { await refresh(); if (active.current) setBusy(false); }
      operation.current = false;
    }
  }
  if (!api.listRemoteInvitations || !api.issueRemoteInvitation || !api.revokeRemoteInvitation) return null;
  return <fieldset data-testid="titansign-remote-invitations">
    <legend>Signature client à distance — recette isolée</legend>
    <p>Mode simulé uniquement. Aucun envoi externe réel et aucune qualification juridique déclarée.</p>
    {message && <p role="status">{message}</p>}
    <button type="button" disabled={busy} onClick={() => void refresh()}>Actualiser les invitations</button>
    {loaded && <ul aria-label="Invitations distantes">
      {rows.map(row => <li key={row.invitation_id}>
        {labels[invitationDisplayState(row, now)]} — expiration : {new Date(row.expires_at).toLocaleString('fr-FR')}
        {canIssue && invitationDisplayState(row, now) === 'issued' && <button type="button" disabled={busy} onClick={() => void revoke(row.invitation_id)}>Révoquer</button>}
      </li>)}
    </ul>}
    {canIssue && loaded && !live && !unknown && <div>
      <label>Nom du signataire<input maxLength={160} value={name} onChange={e=>setName(e.currentTarget.value)} /></label>
      <label>Qualité du signataire<select value={capacity} onChange={e=>setCapacity(e.currentTarget.value as RemoteCapacity)}>
        <option value="client_signatory">Client</option><option value="authorized_representative">Représentant autorisé</option><option value="legal_representative">Représentant légal</option>
      </select></label>
      <label>Contact de simulation (facultatif)<input maxLength={160} value={contact} onChange={e=>setContact(e.currentTarget.value)} /></label>
      <label>Validité<select value={seconds} onChange={e=>setSeconds(Number(e.currentTarget.value))}>
        <option value={900}>15 minutes</option><option value={3600}>1 heure</option><option value={86400}>24 heures maximum</option>
      </select></label>
      <button type="button" disabled={busy || name.trim().length<2} onClick={()=>void issue()}>Créer une invitation de test</button>
    </div>}
    {link && link.expires > now && canIssue && <div>
      <p>Le lien est secret, visible uniquement pendant cette session. Ne pas partager hors recette.</p>
      <button type="button" onClick={async()=>{
        try { await navigator.clipboard.writeText(link.value); if(active.current) setMessage('Lien secret copié.'); }
        catch { if(active.current) setMessage('Copie impossible dans ce navigateur.'); }
      }}>Copier le lien de test</button>
      <button type="button" onClick={()=>setLink(null)}>Effacer le lien</button>
    </div>}
  </fieldset>;
}
