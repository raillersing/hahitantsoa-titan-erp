import { describe, expect, it } from 'vitest';
import { invitationDisplayState, invitationInput, remoteInvitationPath, validatedInvitationLink, type RemoteInvitationIssued } from './remoteInvitation';
const request='11111111-1111-4111-8111-111111111111';
const invitation='22222222-2222-4222-8222-222222222222';
const tenant='33333333-3333-4333-8333-333333333333';
const participant='44444444-4444-4444-8444-444444444444';
const path=`/sign/remote/${tenant}/${invitation}#token=${'a'.repeat(64)}`;
function issued(): RemoteInvitationIssued { return { request_id: request, invitation_id: invitation, tenant_id: tenant, participant_id: participant, state:'issued', expires_at:new Date(Date.now()+60000).toISOString(), signing_path:path, signing_url:'https://remote.example.invalid'+path, masked_recipient:'***', delivery_channel:'simulated_isolated' }; }
describe('remote invitation',()=>{
  it('uses scoped route',()=>{expect(remoteInvitationPath(request)).toBe(`/requests/${request}/remote-invitations/`);expect(remoteInvitationPath(request,invitation)).toBe(`/requests/${request}/remote-invitations/${invitation}/revoke/`);});
  it.each(['', '../a', '00000000-0000-0000-0000-000000000000'])("rejects id %s",(id)=>expect(()=>remoteInvitationPath(id)).toThrow());
  it('normalizes signer',()=>expect(invitationInput(' Alice  Doe ','client_signatory','  ',900).signer_name).toBe('Alice Doe'));
  it.each([0,59,86401,1.5,NaN])('rejects TTL %s',n=>expect(()=>invitationInput('Alice','client_signatory','',n)).toThrow());
  it('accepts correct secret in fragment',()=>expect(validatedInvitationLink(issued(),request)).toBe(issued().signing_url));
  it.each(['http://remote.example.invalid'+path,'https://user@remote.example.invalid'+path,'https://remote.example.invalid'+path.replace('#','?'),'https://remote.example.invalid'+path.replace(tenant,participant),'javascript:alert(1)'])('rejects invalid URL',url=>expect(()=>validatedInvitationLink({...issued(),signing_url:url},request)).toThrow());
  it('rejects cross-request link',()=>expect(()=>validatedInvitationLink(issued(),participant)).toThrow());
  it('rejects expired link',()=>expect(()=>validatedInvitationLink({...issued(),expires_at:'2020-01-01T00:00:00Z'},request)).toThrow());
  it('does not present live delivery as simulated',()=>expect(()=>validatedInvitationLink({...issued(),delivery_channel:'smtp'},request)).toThrow());
  it('shows expired without claiming server mutation',()=>expect(invitationDisplayState({invitation_id:invitation,state:'issued',issued_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01T01:00:00Z',closed_at:null,redeemed_session_id:null})).toBe('expired'));
});
