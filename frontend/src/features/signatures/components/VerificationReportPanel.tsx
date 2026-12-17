import type { VerificationReport } from '../api/titanSignApi';

export interface VerificationReportPanelProps {
  report: VerificationReport;
  onClose?: () => void;
}

const STATUS_LABELS: Record<string, string> = {
  pass: 'Conforme',
  fail: 'Échec',
  valid: 'Valide cryptographiquement',
  invalid: 'Invalide',
  tampered_after_signing: 'Altéré après signature',
  not_present: 'Absente',
  not_applicable: 'Non applicable',
  covers_final_revision: 'Couvre intégralement la révision finale',
  modified_or_partial_coverage: 'Modifications postérieures ou couverture partielle',
  trusted_by_configured_root: 'Chaîne approuvée par l’autorité racine configurée',
  untrusted_chain: 'Autorité racine non reconnue / non approuvée',
  untrusted_or_unknown_root: 'Autorité racine non reconnue / non approuvée',
  no_trust_root_configured: 'Aucune autorité racine configurée (chaîne non établie)',
  no_trust_roots_configured: 'Aucune autorité racine configurée (chaîne non établie)',
  expired_or_not_yet_valid: 'Certificat expiré ou pas encore valide',
  valid_at_check_time: 'Dans la fenêtre de validité',
  expired: 'Certificat expiré',
  not_yet_valid: 'Certificat pas encore valide',
  not_checked_offline: 'Non vérifiée (mode hors ligne — OCSP/CRL non interrogés)',
};

function formatStatus(code: string): string {
  return STATUS_LABELS[code] ?? code;
}

/**
 * Independent 11-dimension PDF & TitanSign verification report display (LOT F).
 * Disclaimers are permanently visible and cannot be dismissed or collapsed.
 */
export function VerificationReportPanel({ report, onClose }: VerificationReportPanelProps) {
  return (
    <section
      role="region"
      aria-label="Rapport de vérification indépendant"
      data-testid="titansign-verification-report"
      style={{
        marginTop: '12px',
        padding: '12px',
        border: '1px solid #cbd5e1',
        borderRadius: '8px',
        backgroundColor: '#f8fafc',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h4 style={{ margin: 0 }}>Rapport de vérification indépendant ({report.verifier_engine})</h4>
        {onClose ? (
          <button type="button" onClick={onClose}>
            Fermer le rapport
          </button>
        ) : null}
      </div>

      <p style={{ marginTop: '6px', fontSize: '0.85rem', color: '#475569' }}>
        Demande <code>{report.request_id}</code> · Vérifié le <code>{report.verified_at_utc}</code>
        {report.trust_chain.is_test_or_lab_pki && report.digital_signature_presence.present ? (
          <>
            {' '}
            · <strong data-testid="titansign-test-pki-badge">PKI DE TEST / LABORATOIRE</strong>
          </>
        ) : null}
      </p>

      <dl style={{ display: 'grid', gap: '6px', margin: '8px 0' }}>
        <div>
          <dt>
            <strong>1. Intégrité du fichier PDF</strong>
          </dt>
          <dd>
            {formatStatus(report.pdf_integrity.status)} — SHA-256 signé :{' '}
            <code>{report.pdf_integrity.actual_signed_pdf_sha256.slice(0, 16)}…</code> (
            {report.pdf_integrity.matches_immutable_receipt
              ? 'correspond au reçu immuable'
              : 'DIVERGENCE avec le reçu immuable'}
            )
          </dd>
        </div>

        <div>
          <dt>
            <strong>2. Signature numérique embarquée (PAdES)</strong>
          </dt>
          <dd>
            {report.digital_signature_presence.inspection_indeterminate
              ? "Inspection cryptographique indéterminée"
              : report.digital_signature_presence.present
              ? `Présente (${report.digital_signature_presence.signature_count}, profil ${report.digital_signature_presence.profile === "unknown" ? "indéterminé" : report.digital_signature_presence.profile})`
              : 'Aucune signature cryptographique embarquée (signature visuelle électronique seule)'}
          </dd>
        </div>

        <div>
          <dt>
            <strong>3. Couverture de la révision finale</strong>
          </dt>
          <dd>{formatStatus(report.final_revision_coverage.status)}</dd>
        </div>

        <div>
          <dt>
            <strong>4. Identité du certificat</strong>
          </dt>
          <dd>
            {report.certificate_identity ? (
              <>
                Sujet : <code>{report.certificate_identity.subject}</code> · Émetteur :{' '}
                <code>{report.certificate_identity.issuer}</code> · Portée :{' '}
                <strong>
                  {report.certificate_identity.seal_scope === 'organizational_seal'
                    ? 'Scellement organisationnel serveur'
                    : "Portée indéterminée"}
                </strong>{' '}
                {report.certificate_identity.is_test_or_lab_pki
                  ? '(Certificat de test / labo)'
                  : report.certificate_identity.is_test_or_lab_pki === false
                    ? '(PKI hors laboratoire déclarée)'
                    : '(Provenance PKI indéterminée)'}
              </>
            ) : (
              'Aucun certificat embarqué'
            )}
          </dd>
        </div>

        <div>
          <dt>
            <strong>5. Validité cryptographique</strong>
          </dt>
          <dd>{formatStatus(report.cryptographic_validity.status)}</dd>
        </div>

        <div>
          <dt>
            <strong>6. Chaîne de confiance selon les racines actuelles</strong>
          </dt>
          <dd>{formatStatus(report.trust_chain.status)}</dd>
        </div>

        <div>
          <dt>
            <strong>7. Validité temporelle du certificat</strong>
          </dt>
          <dd>
            {formatStatus(report.time_validity.status)}
            {report.time_validity.cert_not_after_utc
              ? ` (expire le ${report.time_validity.cert_not_after_utc})`
              : ''}
          </dd>
        </div>

        <div>
          <dt>
            <strong>8. Statut de révocation (OCSP / CRL)</strong>
          </dt>
          <dd>{formatStatus(report.revocation.status)}</dd>
        </div>

        <div>
          <dt>
            <strong>9. Horodatage qualifié / TSA (RFC 3161)</strong>
          </dt>
          <dd>
            {report.tsa.present
              ? `${formatStatus(report.tsa.status)} (${report.tsa.time_utc ?? ''})`
              : 'Absent (PAdES B-B hors ligne)'}
          </dd>
        </div>

        <div>
          <dt>
            <strong>10. Chaîne de preuve électronique TitanSign</strong>
          </dt>
          <dd>
            Mode : <code>{report.titansign_electronic_evidence.signature_mode}</code> · Projection :{' '}
            <code>{report.titansign_electronic_evidence.projection_status ?? 'inconnue'}</code> ·
            Participants enregistrés : {report.titansign_electronic_evidence.participants_count}
          </dd>
        </div>

        <div>
          <dt>
            <strong>11. Limites d’identification et qualification juridique</strong>
          </dt>
          <dd>
            <p style={{ margin: '0 0 4px 0' }}>{report.identification_limits}</p>
            <p style={{ margin: 0 }}>
              Qualification légale revendiquée :{' '}
              <strong>
                {report.legal_qualification_claimed
                  ? 'Oui'
                  : 'Non — vérification technique uniquement'}
              </strong>
            </p>
          </dd>
        </div>
      </dl>

      <div
        role="note"
        aria-label="Avertissements juridiques et techniques permanents"
        data-testid="titansign-verification-disclaimers"
        style={{
          marginTop: '10px',
          padding: '8px 10px',
          borderLeft: '4px solid #b45309',
          backgroundColor: '#fffbeb',
        }}
      >
        <strong>Limites techniques et juridiques (non masquables) :</strong>
        <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
          {report.disclaimers.map((item, idx) => (
            <li key={idx}>{item}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}
