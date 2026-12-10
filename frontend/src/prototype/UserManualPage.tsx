import React, { useMemo, useState } from "react";
import type { AppScope } from "../App";
import {
  formatAriary,
  formatBareRentalCompositionItem,
  useTutorial,
} from "../tutorial";

type UserManualPageProps = { onNavigate: (scope: AppScope, param?: string) => void };
type ManualSection = { id: string; title: string; icon: string; content: React.ReactNode };

const available = "Disponible dans l’application";

export default function UserManualPage({ onNavigate }: UserManualPageProps) {
  const [activeSection, setActiveSection] = useState("start");
  const { liveValues } = useTutorial();
  const { terms } = liveValues;
  const syncBadgeLabel =
    liveValues.source === "live" || liveValues.source === "partial"
      ? "Paramètres synchronisés en direct"
      : "Barèmes de référence";

  const sections = useMemo<ManualSection[]>(() => [
    {
      id: "start",
      title: "1. Bien démarrer & Navigation",
      icon: "fa-rocket",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Bienvenue sur <strong>Ergon ERP</strong>, la plateforme unifiée de gestion opérationnelle pour <strong>Hahitantsoa</strong> (domaine événementiel & salle) et <strong>Titan Rental</strong> (location de matériel).
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li><strong>Authentification</strong> : Connectez-vous avec votre identifiant et votre mot de passe nominatif attribué.</li>
            <li><strong>Menu latéral</strong> : Naviguez entre les espaces commerciaux (Réservations, Clients, Sets, Services), opérationnels (Planning, Préparation, Livraison, Retours, Casse & Caution) et financiers (Caisse, Opérations commerciales, Rapports). Les références métier utilisent actuellement <code>{liveValues.titanPrefix}</code> pour Titan et <code>{liveValues.hahitantsoaPrefix}</code> pour Hahitantsoa.</li>
            <li><strong>Rôles & Habilitations</strong> : L'ERP distingue les rôles métier (Gérant, Commercial, Comptable, Caissier, Magasinier, Livreur…), la gestion des collaborateurs (<code>identity_admin</code>), le statut technique (<code>is_staff</code>) et les capacités de plateforme. Votre session active : <strong>{liveValues.userRolesSummary}</strong>.</li>
            <li><strong>Indicateur d'état</strong> : Le badge en haut à droite indique l'état de la connexion en direct avec le serveur d'agence.</li>
          </ol>
          <Info title="Recommandation de sécurité" tone="amber">
            Ne partagez jamais vos identifiants. Chaque validation financière et confirmation contractuelle est durablement tracée et auditée sous votre nom.
          </Info>
        </>
      ),
    },
    {
      id: "clients",
      title: "2. Clients, Contacts & Rendez-vous",
      icon: "fa-users",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            L'espace <strong>Clients & Prospects</strong> (<code>#customers</code>) centralise la gestion de vos contacts particuliers et entreprises.
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li><strong>Création guidée en 5 étapes</strong> : Sélectionnez <em>Particulier</em> (Nom, Prénom, CIN, Téléphones) ou <em>Entreprise / Association</em> (Raison sociale, NIF, STAT, RCS, Représentant légal), vérifiez l'absence de doublon et validez le récapitulatif.</li>
            <li><strong>Pièces jointes & KYC</strong> : L'usage des pièces d'identité (CIN, passeport) est expliqué avant collecte et leur consultation reste réservée aux collaborateurs habilités.</li>
            <li><strong>Points de contact multiples</strong> : Enregistrez plusieurs numéros de téléphone et emails avec leurs libellés (ex : Conjoint, Organisateur, Assistant).</li>
            <li><strong>Dates souhaitées & Visites</strong> : Enregistrez les dates souhaitées (<code>#desired-dates</code>) et planifiez les visites dans l'agenda des visiteurs (<code>#agenda-visitors</code>) ; la conversion prépare le suivi sans créer automatiquement de brouillon ni de proforma.</li>
          </ol>
          <Info title="Continuité contractuelle" tone="blue">
            Les coordonnées et identifiants fiscaux saisis sur la fiche client sont automatiquement réinjectés dans les factures proformas et les contrats officiels.
          </Info>
        </>
      ),
    },
    {
      id: "hahitantsoa",
      title: "3. Réservations Hahitantsoa (Salle & Événement)",
      icon: "fa-champagne-glasses",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Le parcours <strong>Hahitantsoa</strong> (<code>#hahitantsoa</code>) gère l'organisation complète des réceptions au domaine selon les conditions commerciales actuellement configurées dans l'ERP (<code>#hahitantsoa-settings</code>).
          </p>
          <div className="mt-4 rounded-xl border border-indigo-100 bg-indigo-50/50 p-4 space-y-2 text-xs sm:text-sm text-slate-800">
            <p className="font-bold text-indigo-900">Barèmes et Conditions Hahitantsoa en vigueur :</p>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Forfait Location Nue de base</strong> : <strong>{formatAriary(terms.base_space_rental_amount)}</strong> incluant jusqu'à <strong>{terms.included_guest_count} convives</strong>.</li>
              <li><strong>Dépassement d'invités</strong> : <strong>+{formatAriary(terms.excess_guest_amount)}</strong> par convive supplémentaire au-delà de {terms.included_guest_count}.</li>
              <li><strong>Accès préparatifs (Article 3)</strong> : <strong>15h30</strong> (aucun événement la veille), <strong>23h30</strong> (événement en journée la veille) ou <strong>07h00 le Jour J</strong> (option nuit 1 ou 2 la veille) — Libération de jour à <strong>20h00</strong>.</li>
              <li><strong>Option Nuit 1</strong> : <strong>+{formatAriary(terms.night_option_1_amount)}</strong> (Fin de réception 21h00, libération 22h30).</li>
              <li><strong>Option Nuit 2</strong> : <strong>+{formatAriary(terms.night_option_2_amount)}</strong> (Fin de réception 00h00, libération 03h30).</li>
              <li><strong>Sécurité de Nuit (Option Nuit 2 uniquement)</strong> : <strong>{formatAriary(terms.night_security_amount)}</strong> — s'applique exclusivement à l'Option Nuit 2 et reste hors total proforma/facture.</li>
              <li><strong>Versement contractuel (Article 5)</strong> : <strong>{formatAriary(terms.bare_deposit_amount)}</strong> (location nue) ou <strong>{formatAriary(terms.logistics_deposit_amount)}</strong> (avec logistique), puis 50% du solde à M-1 (J-30) et solde restant + caution à J-10.</li>
              <li><strong>Validité du contrat</strong> : <strong>{terms.contract_validity_days} jours</strong> à compter de l'émission.</li>
              <li><strong>Caution de garantie</strong> : <strong>{formatAriary(terms.caution_amount)}</strong> (Obligatoire, restituée après contrôle contradictoire de retour).</li>
            </ul>

            <div className="mt-3 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700">
              <p className="font-bold text-slate-900 mb-1"><i className="fa-solid fa-clipboard-list text-indigo-600 mr-1"></i> Composition de la Location Nue (Inventaire contractuel) :</p>
              <p>Selon les paramètres actifs, toute réservation de salle nue Hahitantsoa comprend les <strong>{terms.bare_rental_composition.length}</strong> éléments suivants :</p>
              <ul className="list-disc pl-5 mt-1 space-y-0.5 text-slate-600">
                {terms.bare_rental_composition.map((item, idx) => (
                  <li key={`${item.label}-${idx}`}>{formatBareRentalCompositionItem(item)}</li>
                ))}
              </ul>
              <p className="mt-1.5 text-slate-500 italic">Cette liste est paramétrable dans « Conditions Hahitantsoa » et suivie lors des passations.</p>
            </div>
          </div>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li>Ouvrez l'assistant de nouvelle réservation (<code>#reservation-new</code>) et sélectionnez <strong>Hahitantsoa</strong>.</li>
            <li>Renseignez le client, la date, le type d'événement (Mariage, Fiançailles, Anniversaire, Banquet d'entreprise) et le nombre d'invités.</li>
            <li>Sélectionnez les prestations de scénographie souhaitées (tarifées au forfait fixe, par ligne, à l'unité ou sur devis).</li>
            <li>Le calculateur affiche en temps réel le total, le versement contractuel requis et la caution.</li>
          </ol>
        </>
      ),
    },
    {
      id: "titan",
      title: "4. Titan Rental (Location Pure de Matériel)",
      icon: "fa-truck",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Le parcours <strong>Titan Rental</strong> (<code>#titan</code>) est exclusivement dédié à la location de matériels événementiels (chaises, tables, vaisselle, tentes, sono, éclairage).
          </p>
          <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs sm:text-sm text-amber-900 space-y-1">
            <p className="font-bold"><i className="fa-solid fa-shield-halved mr-1"></i> Frontière Métier Inviolable :</p>
            <p>Titan Rental n'expose <strong>JAMAIS</strong> de salles, lieux de réception, services traiteur ou prestations événementielles. Il accepte uniquement les articles individuels et les packs de matériel.</p>
          </div>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li>Sélectionnez <strong>Titan Rental</strong> dans l'assistant de réservation.</li>
            <li>Définissez les dates de mise à disposition et de restitution du matériel.</li>
            <li>Sélectionnez les articles du catalogue ou choisissez un <strong>Pack de matériel prêt à l'emploi</strong>.</li>
            <li>Spécifiez le mode logistique (Livraison par Titan ou Retrait client au dépôt).</li>
            <li>Émettez le proforma puis le contrat officiel : selon DEC-009, la signature d'un contrat non expiré précède le versement de l'acompte Titan (<strong>{liveValues.titanDepositPercent}%</strong>) et la confirmation.</li>
          </ol>
        </>
      ),
    },
    {
      id: "packages",
      title: "5. Packages Commerciaux & Offres Clé en main",
      icon: "fa-boxes-packing",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Le <strong>Générateur de Packages</strong> (<code>#packages</code>) vous permet de concevoir des formules attractives combinant plusieurs articles avec une remise forfaitaire.
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li><strong>Photos & Visuels</strong> : Glissez-déposez une photo locale ou saisissez une URL d'image pour illustrer le pack.</li>
            <li><strong>Calculateur de remise</strong> : Le système compare automatiquement la somme au détail des articles avec votre tarif forfaitaire et affiche l'économie réalisée par le client.</li>
            <li><strong>3 Modes de vue</strong> : Visualisez vos packs sous forme de <em>Cartes Visuelles</em> (pour la présentation client), de <em>Fiches Détaillées</em> ou de <em>Tableau de Gestion</em>.</li>
            <li><strong>Duplication rapide</strong> : Dupliquez un pack existant en un clic pour créer rapidement une variante (ex : déclinaison 100 pax / 200 pax).</li>
          </ol>
        </>
      ),
    },
    {
      id: "confirmation",
      title: "6. Tunnel de Confirmation à 5 Prérequis",
      icon: "fa-lock",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Pour garantir une sécurité juridique et financière totale sur <strong>Hahitantsoa comme sur Titan (DEC-009)</strong>, une réservation en statut <em>Brouillon / Devis</em> ne peut être convertie en <strong>Réservation Confirmée</strong> qu'après validation stricte des <strong>5 prérequis cumulatifs</strong> :
          </p>
          <div className="mt-4 space-y-2">
            {[
              ["1. Contrat Officiel Valide Généré", `Le contrat officiel A4 doit être émis et non expiré (validité Hahitantsoa actuelle : ${terms.contract_validity_days} jours). Un contrat expiré bloque paiements et confirmation.`],
              ["2. Contrat Signé par le Client", "L'accord formel du client doit être enregistré et daté dans l'application avant tout encaissement d'acompte."],
              ["3. Acompte Obligatoire Encaissé", `Versement contractuel validé (${formatAriary(terms.bare_deposit_amount)} nue / ${formatAriary(terms.logistics_deposit_amount)} logistique pour Hahitantsoa ; ${liveValues.titanDepositPercent}% pour Titan).`],
              ["4. Disponibilité Revalidée", "Le système revérifie automatiquement sous verrou transactionnel l'absence de conflit sur la salle et les matériels."],
              ["5. Autorisation & Audit Backend", "Un opérateur habilité valide la confirmation finale avec trace d'audit inviolable. Le guidage distingue blocage métier réel, attente d'un collègue habilité ou état neutre « Confirmation en attente — vérification nécessaire »."],
            ].map(([title, desc], index) => (
              <div key={index} className="flex items-start gap-3 rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs sm:text-sm">
                <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700 font-bold text-xs">{index + 1}</div>
                <div>
                  <strong className="text-slate-900">{title}</strong>
                  <p className="text-slate-600 mt-0.5">{desc}</p>
                </div>
              </div>
            ))}
          </div>
        </>
      ),
    },
    {
      id: "logistics",
      title: "7. Logistique, Préparation & Sortie de Stock",
      icon: "fa-truck-ramp-box",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            La gestion opérationnelle du matériel s'effectue via les écrans d'inventaire (statuts <strong>OK</strong>, <strong>Bas</strong>, <strong>Rupture</strong>, <strong>Inactif</strong>) et de logistique :
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li><strong>Préparation de Stock (<code>#stock-preparation</code>)</strong> : L'équipe dépôt prépare les articles et valide le statut « Prêt » (le bouton d'impression affiche « Bon de préparation indisponible » tant que le document dédié n'est pas raccordé).</li>
            <li><strong>Bon de Livraison (BL) (<code>#logistics-dispatch</code>)</strong> : Dès le départ du camion ou la mise à disposition au client, le BL est émis et signé contradictoirement.</li>
            <li><strong>Mouvement de stock effectif</strong> : La sortie de stock comptable et physique s'opère formellement à la passation validée.</li>
          </ol>
        </>
      ),
    },
    {
      id: "returns",
      title: "8. Retours, Constat de Casse & Cautions",
      icon: "fa-rotate-left",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            À la fin de l'événement ou de la période de location, la clôture matérielle et financière se déroule en 3 étapes :
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li><strong>Pointage des Retours (<code>#logistics-returns</code>)</strong> : L'agent de réception pointe chaque article retourné et qualifie les quantités : <em>Bon état</em>, <em>Cassé / Détérioré</em>, <em>Manquant</em> ou <em>Mixte</em>.</li>
            <li><strong>Règlement de Casse (<code>#breakage-loss</code>)</strong> : En cas de détérioration ou perte, la valorisation suit la grille tarifaire officielle (Annexe 3 du contrat).</li>
            <li><strong>Restitution de Caution (<code>#caution</code>) & Clôture</strong> : La caution déposée (montant forfaitaire Hahitantsoa actuel : <strong>{formatAriary(terms.caution_amount)}</strong>) sert à couvrir la casse éventuelle avant restitution du reliquat ; la clôture définitive vérifie ensuite la cohérence nette entre contrat, factures rectificatives, avoirs, paiements et remboursements.</li>
          </ol>
        </>
      ),
    },
    {
      id: "cashbox",
      title: "9. Caisse, Opérations Commerciales & Tickets 80 mm",
      icon: "fa-cash-register",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            L'espace financier garantit une gestion étanche de la trésorerie et des justificatifs comptables :
          </p>
          <ul className="mt-4 list-disc space-y-2 pl-5 text-slate-700">
            <li><strong>Sessions de Caisse (<code>#cashbox</code>)</strong> : Ouverture de session avec fond de caisse, encaissements, comptage physique contradictoire, édition du <strong>Journal Z (80 mm ou A4)</strong> et réouverture tracée réservée au superviseur habilité.</li>
            <li><strong>Reçus Thermiques 80 × 104 mm</strong> : Pour chaque acompte ou règlement (Espèces / Caisse, Virement bancaire, Versement, Chèque, MVola, Orange Money, Mobile Money, Taptap Send), imprimez le reçu thermique conforme.</li>
            <li><strong>Opérations Commerciales (<code>#commercial-ops</code>)</strong> : Suivi des factures et règlements, avec l'indicateur <em>« Écart entre facturation et encaissements »</em> (<code>max(0, total facturé − encaissements confirmés)</code>, incluant les encaissements de dossiers sans facture) et le lien <em>« Voir les factures ouvertes »</em> pour consulter chaque solde individuel.</li>
          </ul>
        </>
      ),
    },
    {
      id: "amendments",
      title: "10. Avenants & Modifications de Contrat",
      icon: "fa-file-signature",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Toute modification convenue après signature (changement d'horaire, ajout d'invités, options de nuit, articles supplémentaires ou avenant correctif après facturation/sortie dans les cas autorisés) fait l'objet d'un <strong>Avenant Contractuel</strong> sans jamais écraser les pièces historiques ni les dossiers clôturés :
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li>Ouvrez le dossier de réservation concerné.</li>
            <li>Accédez à la section <strong>Avenants</strong> pour préparer la révision.</li>
            <li>Le système exécute un <em>contrôle de disponibilité</em> et prépare la régularisation documentaire (facture rectificative ou avoir) ainsi que l'impact sur les obligations de règlement ou remboursement.</li>
            <li>Faites signer l'avenant officiel avant application et mise à jour de l'échéancier.</li>
          </ol>
        </>
      ),
    },
    {
      id: "audit",
      title: "11. Planning, Reporting & Journal d'Audit",
      icon: "fa-chart-pie",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            Outils de pilotage et de contrôle pour la direction et les équipes habilitées :
          </p>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            {[
              ["Planning Général (#planning)", "Visualisation globale du calendrier des événements, des disponibilités de la salle et des réservations de matériel."],
              ["Rapports & Exports CSV (#reports)", "7 catégories filtrées selon vos droits (Réservations, Ventes & Facturation, Paiements, Prospects, Logistique, Inventaire, Documents) + 4 exports comptables CSV PCG 2005 (Facturier TVA 20%, Journal des Règlements, Balance des Cautions, Registre de la Casse)."],
              ["Administration & Habilitations (#admin)", "5 onglets (Utilisateurs, Rôles, Numérotation, Paramètres, Sessions), rôles du catalogue et personnalisés, aperçu des droits avant validation, diff de modification et vérification après rechargement."],
              ["Journal d'Audit (#audit) & RH (#hr)", "Historique exhaustif et horodaté des actions sensibles, plus suivi du personnel et des règles de paie selon vos droits."],
            ].map(([title, desc], i) => (
              <div key={i} className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                <h4 className="font-bold text-slate-900 text-sm">{title}</h4>
                <p className="mt-1 text-xs text-slate-600 leading-relaxed">{desc}</p>
              </div>
            ))}
          </div>
        </>
      ),
    },
    {
      id: "support",
      title: "12. Aide, Raccourcis & Signalements",
      icon: "fa-headset",
      content: (
        <>
          <p className="text-slate-700 leading-relaxed">
            En cas de difficulté ou de comportement inattendu lors de votre utilisation :
          </p>
          <ol className="mt-4 list-decimal space-y-2 pl-5 text-slate-700">
            <li>Consultez la rubrique correspondante de ce manuel utilisateur ou relancez un guide interactif depuis <strong>Aide & Support</strong>.</li>
            <li>Ouvrez l'écran <strong>Aide & Support (<code>#help</code>)</strong> pour transmettre un signalement détaillé (sans données sensibles ni mots de passe) à l'administrateur technique.</li>
            <li>En cas de coupure réseau temporaire, l'application vous avertit par un bandeau d'alerte et reprend automatiquement dès la reconnexion au serveur d'agence.</li>
          </ol>
          <button
            type="button"
            onClick={() => onNavigate("help")}
            className="mt-4 rounded-xl bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white shadow-md hover:bg-indigo-500 transition"
          >
            Ouvrir l'Espace Aide & Support
          </button>
        </>
      ),
    },
  ], [liveValues, terms, onNavigate]);

  const current = sections.find((section) => section.id === activeSection) ?? sections[0];

  return (
    <div className="page active space-y-6">
      <header className="rounded-2xl bg-gradient-to-r from-slate-950 via-slate-900 to-indigo-950 p-6 sm:p-8 text-white shadow-xl border border-slate-800">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-widest text-indigo-400">Documentation Officielle</p>
            <h1 className="mt-1 text-2xl sm:text-3xl font-extrabold">Manuel Utilisateur Ergon ERP</h1>
            <p className="mt-2 max-w-3xl text-xs sm:text-sm text-slate-300">
              Guide complet des fonctionnalités, parcours métier, règles de confirmation et processus opérationnels pour Hahitantsoa et Titan Rental.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <span className="rounded-full bg-emerald-500/20 border border-emerald-500/30 px-3 py-1 text-xs font-bold text-emerald-300">{available}</span>
            <span className="rounded-full bg-indigo-500/20 border border-indigo-500/30 px-3 py-1 text-xs font-bold text-indigo-300">{syncBadgeLabel}</span>
          </div>
        </div>
      </header>

      <div className="grid gap-6 lg:grid-cols-[280px_minmax(0,1fr)]">
        <nav aria-label="Sections du manuel" className="h-fit rounded-2xl border border-slate-200 bg-white p-3 shadow-sm lg:sticky lg:top-6 space-y-1">
          {sections.map((section) => (
            <button
              key={section.id}
              type="button"
              onClick={() => setActiveSection(section.id)}
              className={`flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-left text-xs sm:text-sm font-semibold transition ${
                activeSection === section.id
                  ? "bg-indigo-600 text-white shadow-sm"
                  : "text-slate-700 hover:bg-slate-100"
              }`}
            >
              <i className={`fa-solid ${section.icon} w-5 text-center`} aria-hidden="true"></i>
              <span className="truncate">{section.title}</span>
            </button>
          ))}
        </nav>

        <article className="min-h-[560px] rounded-2xl border border-slate-200 bg-white p-6 sm:p-8 shadow-sm flex flex-col justify-between">
          <div>
            <div className="flex items-start gap-4 border-b border-slate-100 pb-5">
              <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-indigo-50 text-xl text-indigo-600">
                <i className={`fa-solid ${current.icon}`} aria-hidden="true"></i>
              </div>
              <div>
                <p className="text-xs font-bold uppercase tracking-widest text-indigo-600">
                  Section {sections.indexOf(current) + 1} / {sections.length}
                </p>
                <h2 className="mt-1 text-xl sm:text-2xl font-bold text-slate-900">{current.title}</h2>
              </div>
            </div>

            <div className="mt-6 text-sm leading-relaxed">{current.content}</div>
          </div>

          <div className="mt-10 flex justify-between border-t border-slate-100 pt-4">
            <button
              type="button"
              disabled={sections.indexOf(current) === 0}
              onClick={() => setActiveSection(sections[Math.max(0, sections.indexOf(current) - 1)].id)}
              className="rounded-xl border border-slate-300 px-4 py-2 text-xs sm:text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40 transition"
            >
              ← Précédent
            </button>
            <button
              type="button"
              disabled={sections.indexOf(current) === sections.length - 1}
              onClick={() => setActiveSection(sections[Math.min(sections.length - 1, sections.indexOf(current) + 1)].id)}
              className="rounded-xl bg-indigo-600 px-5 py-2 text-xs sm:text-sm font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40 transition"
            >
              Suivant →
            </button>
          </div>
        </article>
      </div>
    </div>
  );
}

function Info({ title, tone, children }: { title: string; tone: "blue" | "green" | "amber"; children: React.ReactNode }) {
  const colors = {
    blue: "border-blue-200 bg-blue-50 text-blue-900",
    green: "border-emerald-200 bg-emerald-50 text-emerald-900",
    amber: "border-amber-200 bg-amber-50 text-amber-900",
  };
  return (
    <div className={`mt-5 rounded-xl border p-4 ${colors[tone]}`}>
      <p className="font-bold text-xs sm:text-sm">{title}</p>
      <p className="mt-1 text-xs sm:text-sm leading-relaxed">{children}</p>
    </div>
  );
}

