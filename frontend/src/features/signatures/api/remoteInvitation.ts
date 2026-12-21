/** Staff-only wire contract. The server remains authoritative for RBAC and lifecycle. */
export type RemoteCapacity = 'client_signatory' | 'authorized_representative' | 'legal_representative';
export interface RemoteInvitationInput {
  signer_name: string;
  signer_capacity: RemoteCapacity;
  recipient_contact: string;
  lifetime_seconds: number;
}
export interface RemoteInvitationRow {
  invitation_id: string;
  state: 'issued' | 'revoked' | 'redeemed' | 'expired';
  issued_at: string;
  expires_at: string;
  closed_at: string | null;
  redeemed_session_id: string | null;
}
export interface RemoteInvitationIssued {
  invitation_id: string;
  tenant_id: string;
  request_id: string;
  participant_id: string;
  state: 'issued';
  expires_at: string;
  signing_url: string;
  signing_path: string;
  masked_recipient: string;
  delivery_channel: string;
}
export interface RemoteInvitationApi {
  listRemoteInvitations?(requestId: string): Promise<RemoteInvitationRow[]>;
  issueRemoteInvitation?(requestId: string, input: RemoteInvitationInput): Promise<RemoteInvitationIssued>;
  revokeRemoteInvitation?(requestId: string, invitationId: string): Promise<{invitation_id: string; state: string}>;
}
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export function validRemoteId(value: unknown): value is string {
  return typeof value === 'string' && uuid.test(value) && value !== '00000000-0000-0000-0000-000000000000';
}
export function remoteInvitationPath(requestId: string, invitationId?: string): string {
  if (!validRemoteId(requestId) || (invitationId !== undefined && !validRemoteId(invitationId))) {
    throw new Error('signature_invalid_request');
  }
  return `/requests/${requestId}/remote-invitations/` + (invitationId ? `${invitationId}/revoke/` : '');
}
export function invitationInput(name: string, capacity: RemoteCapacity, contact: string, seconds: number): RemoteInvitationInput {
  const signer_name = name.trim().replace(/\s+/g, ' ');
  const recipient_contact = contact.trim();
  if (signer_name.length < 2 || signer_name.length > 160 || recipient_contact.length > 160 ||
      !['client_signatory', 'authorized_representative', 'legal_representative'].includes(capacity) ||
      !Number.isInteger(seconds) || seconds < 60 || seconds > 86400) throw new Error('signature_invalid_request');
  return {signer_name, signer_capacity: capacity, recipient_contact, lifetime_seconds: seconds};
}
export function validatedInvitationLink(row: RemoteInvitationIssued, requestId: string): string {
  if (!validRemoteId(row.invitation_id) || !validRemoteId(row.tenant_id) || !validRemoteId(row.participant_id) ||
      row.request_id !== requestId || !validRemoteId(requestId) || row.state !== 'issued' ||
      row.delivery_channel !== 'simulated_isolated' || !Number.isFinite(Date.parse(row.expires_at)) ||
      Date.parse(row.expires_at) <= Date.now()) throw new Error('signature_invalid_request');
  const url = new URL(row.signing_url);
  const path = `/sign/remote/${row.tenant_id}/${row.invitation_id}`;
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.pathname !== path ||
      !/^#token=[0-9a-f]{64}$/.test(url.hash) || row.signing_path !== path + url.hash ||
      url.href !== row.signing_url) throw new Error('signature_invalid_request');
  return url.href;
}
export function invitationDisplayState(row: RemoteInvitationRow, now = Date.now()): RemoteInvitationRow['state'] | 'unknown' {
  if (!['issued', 'revoked', 'redeemed', 'expired'].includes(row.state)) return 'unknown';
  const expires = Date.parse(row.expires_at);
  if (!Number.isFinite(expires)) return 'unknown';
  return row.state === 'issued' && expires <= now ? 'expired' : row.state;
}
