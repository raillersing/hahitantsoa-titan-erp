# TS-004A — Classification du schéma PostgreSQL observé

## Statut

Inventaire extrait du [job 144166957950](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47081639893/job/144166957950), PR #950, SHA 106798aa93f26795719c575bcf1e7809a075ea98. CI post-fusion [47082394458](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47082394458) success, main c791b069348adb852257a6d055152cfaaf0a4fee. Le schéma est celui de la base CI synthétique migrée, pas la base client. 89 modèles enregistrés dont 3 intermédiaires auto-created, 89 tables gérées, 90 physiques (django_migrations en plus), 268 relations concrètes déclarées dans les métadonnées, 71 entrées uniques hors clés primaires selon introspection. Les entrées uniques peuvent inclure index ; ce comptage n'implique pas 71 contraintes SQL de type UNIQUE. Aucune donnée métier lue. Les listes ci-dessous sont issues du journal d'introspection, la classification est une proposition à revoir (pas une preuve d'isolation).

## Règles de classification

- TENANT (69) : propriété entreprise explicite cible ; FK vers parents privés à contrôler dans la DB et services ; préserver scopes métiers et historique.
- GLOBAL (6) : identité, catalogue ou sécurité plateforme ; pas d'exposition globale automatique à un tenant.
- BOUNDARY (5) : infrastructure de session/administration ou grants historiques ; séparer autorisation plateforme et contexte entreprise.
- SPLIT (9) : modèle mixte à scinder ou à classifier par politique explicite ; aucun fallback global pour données client. Décision canonique et migration avant activation SaaS.

Total 89 modèles. Le registre ne compte pas les quatre classes abstraites ni django_migrations comme modèles applicatifs. Les catégories peuvent évoluer après revue mais chaque changement doit être tracé. Les 89 labels exacts sont le point de départ, pas une liste statique à considérer définitive.

## Registre des modèles

| Modèle Django | Table PostgreSQL | Classe proposée | Relations concrètes | Point de décision |
|---|---|---|---:|---|
| `admin.LogEntry` | `django_admin_log` | BOUNDARY | 2 | Administration plateforme ; accès aux objets tenant à contrôler séparément, ne jamais exposer le log brut au tenant. |
| `audit.AuditEvent` | `audit_auditevent` | SPLIT | 1 | Séparer événement plateforme et événement tenant ; cible polymorphe explicitement résolue. |
| `auth.Group` | `auth_group` | GLOBAL | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `auth.Group_permissions` | `auth_group_permissions` | GLOBAL | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `auth.Permission` | `auth_permission` | GLOBAL | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `auth.User` | `auth_user` | GLOBAL | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `auth.User_groups` | `auth_user_groups` | BOUNDARY | 2 | Grant historique global : ne pas utiliser pour accorder des capacités multi-tenant ; migration contrôlée vers memberships. |
| `auth.User_user_permissions` | `auth_user_user_permissions` | BOUNDARY | 2 | Permissions directes globales : auditer avant changement de contexte ; pas de grant tenant implicite. |
| `billing.BillingCreditNote` | `billing_billingcreditnote` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingInstallmentAllocation` | `billing_billinginstallmentallocation` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingInvoice` | `billing_billinginvoice` | TENANT | 7 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingInvoiceInstallment` | `billing_billinginvoiceinstallment` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingInvoiceNumberingPolicy` | `billing_billinginvoicenumberingpolicy` | TENANT | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingInvoiceSettlement` | `billing_billinginvoicesettlement` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `billing.BillingRefundObligation` | `billing_billingrefundobligation` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `blacklist.BlacklistedIntervenant` | `blacklist_blacklistedintervenant` | TENANT | 2 | Tenant privé par défaut ; aucune mutualisation de données personnelles. |
| `cashbox.CashboxClosureAttempt` | `cashbox_cashboxclosureattempt` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `cashbox.CashboxClosureValidation` | `cashbox_cashboxclosurevalidation` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `cashbox.CashboxMovement` | `cashbox_cashboxmovement` | TENANT | 7 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `cashbox.CashboxOperatorAccount` | `cashbox_cashboxoperatoraccount` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `cashbox.CashboxReopenEvent` | `cashbox_cashboxreopenevent` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `cashbox.CashboxSession` | `cashbox_cashboxsession` | TENANT | 6 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `contenttypes.ContentType` | `django_content_type` | GLOBAL | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `customers.Customer` | `customers_customer` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `customers.CustomerContactPoint` | `customers_customercontactpoint` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `customers.DesiredDateWaitlistEntry` | `customers_desireddatewaitlistentry` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `documents.DocumentInstance` | `documents_documentinstance` | TENANT | 6 | Révision future liée au tenant et au PDF exact ; parents optionnels doivent être cohérents. |
| `documents.DocumentTemplate` | `documents_documenttemplate` | SPLIT | 0 | Catalogue système immuable possible ; template personnalisé tenant-owned ; activation et code à revoir. |
| `documents.DocumentTemplateVersion` | `documents_documenttemplateversion` | SPLIT | 1 | Hérite du périmètre du parent ; version historique non réaffectable. |
| `documents.NumberingSequence` | `documents_numberingsequence` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `documents.UploadedAttachment` | `documents_uploadedattachment` | TENANT | 5 | Fichier privé, ownership explicite même si parent facultatif ; aucun chemin public. |
| `excel_import.ImportJob` | `excel_import_importjob` | TENANT | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `finance.FinanceAccount` | `finance_financeaccount` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `finance.FinanceBankProfile` | `finance_financebankprofile` | TENANT | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `finance.FinancialCategory` | `finance_financialcategory` | SPLIT | 0 | Catalogue système éventuel distinct des catégories personnalisées ; préserver écritures historiques. |
| `finance.FinancialJournalEntry` | `finance_financialjournalentry` | TENANT | 8 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaCommercialTerms` | `hahitantsoa_hahitantsoacommercialterms` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaEventCloseout` | `hahitantsoa_hahitantsoaeventcloseout` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaEventDraft` | `hahitantsoa_hahitantsoaeventdraft` | TENANT | 7 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaEventDraftAmendmentRequest` | `hahitantsoa_hahitantsoaeventdraftamendmentrequest` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaEventDraftAmendmentRequestLine` | `hahitantsoa_hahitantsoaeventdraftamendmentrequestline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaEventDraftLine` | `hahitantsoa_hahitantsoaeventdraftline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaService` | `hahitantsoa_hahitantsoaservice` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaVenue` | `hahitantsoa_hahitantsoavenue` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hahitantsoa.HahitantsoaVenueOccupancyLock` | `hahitantsoa_hahitantsoavenueoccupancylock` | TENANT | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hr_payroll.AdvanceRequest` | `hr_payroll_advancerequest` | TENANT | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hr_payroll.Employee` | `hr_payroll_employee` | TENANT | 0 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hr_payroll.LeaveRequest` | `hr_payroll_leaverequest` | TENANT | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hr_payroll.PaySlip` | `hr_payroll_payslip` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `hr_payroll.PayrollRuleSet` | `hr_payroll_payrollruleset` | SPLIT | 2 | Référentiels légaux globaux possibles ; règles de paie spécifiques restent privées et versionnées. |
| `identity.ApplicationRole` | `identity_applicationrole` | SPLIT | 2 | Définitions de rôles système globales ; rôles personnalisés tenant-owned à définir ; aucun changement des capacités acceptées. |
| `identity.LoginAttemptBucket` | `identity_loginattemptbucket` | GLOBAL | 0 | Protection authentification globale ; éviter duplication des limites par tenant. |
| `identity.UserDeviceSession` | `identity_userdevicesession` | BOUNDARY | 2 | Identité et révocation globales ; contexte tenant par requête authentifiée et membership active. |
| `identity.UserRoleAssignment` | `identity_userroleassignment` | SPLIT | 5 | Grants historiques globaux : migration vers appartenance ; pas de copie automatique du rôle staff. |
| `inventory.InventoryAvailability` | `inventory_inventoryavailability` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryCautionRefundObligation` | `inventory_inventorycautionrefundobligation` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryDamageLossExcessReceivable` | `inventory_inventorydamagelossexcessreceivable` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryDamageLossSettlement` | `inventory_inventorydamagelosssettlement` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryDamageLossSettlementExecution` | `inventory_inventorydamagelosssettlementexecution` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryDamageLossSettlementLine` | `inventory_inventorydamagelosssettlementline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryItem` | `inventory_inventoryitem` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryReturnOperation` | `inventory_inventoryreturnoperation` | TENANT | 7 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryReturnOperationLine` | `inventory_inventoryreturnoperationline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryStockAlert` | `inventory_inventorystockalert` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryStockMovement` | `inventory_inventorystockmovement` | TENANT | 10 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `inventory.InventoryStorageLocation` | `inventory_inventorystoragelocation` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `logistics.LogisticsEvent` | `logistics_logisticsevent` | TENANT | 5 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `logistics.LogisticsEventItemLine` | `logistics_logisticseventitemline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `logistics.TitanClosedDay` | `logistics_titanclosedday` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `material_package.MaterialPackage` | `material_package_materialpackage` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `material_package.MaterialPackageLine` | `material_package_materialpackageline` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `notifications.BugReport` | `notifications_bugreport` | SPLIT | 1 | Support plateforme à distinguer du rapport tenant, avec accès limité et audité. |
| `notifications.PaymentReminderDispatch` | `notifications_paymentreminderdispatch` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `notifications.SystemNotification` | `notifications_systemnotification` | SPLIT | 1 | Notifications métier liées au tenant et destinataire ; messages plateforme séparés. |
| `payments.Payment` | `payments_payment` | TENANT | 8 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `payments.PaymentReconciliationAllocation` | `payments_paymentreconciliationallocation` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `payments.PaymentReconciliationImport` | `payments_paymentreconciliationimport` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `payments.PaymentReconciliationLine` | `payments_paymentreconciliationline` | TENANT | 3 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `procurement.PurchaseOrder` | `procurement_purchaseorder` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `procurement.QuickExpense` | `procurement_quickexpense` | TENANT | 1 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationCloseout` | `reservations_reservationcloseout` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationDraft` | `reservations_reservationdraft` | TENANT | 8 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationDraftAmendment` | `reservations_reservationdraftamendment` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationDraftLine` | `reservations_reservationdraftline` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationWizardFile` | `reservations_reservationwizardfile` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationWizardProformaOperation` | `reservations_reservationwizardproformaoperation` | TENANT | 2 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `reservations.ReservationWizardSession` | `reservations_reservationwizardsession` | TENANT | 6 | Ownership entreprise ; vérifier parents, attribution et accès objet. |
| `sessions.Session` | `django_session` | BOUNDARY | 0 | Session Django globale ; sélection tenant à revalider côté serveur sur chaque action. |
| `visits.VisitAppointment` | `visits_visitappointment` | TENANT | 4 | Ownership entreprise ; vérifier parents, attribution et accès objet. |

## Registre des unicités non-PK

SCOPE_REVIEW : clé métier, référence, unicité ou idempotence à revoir pour le périmètre tenant ; aucune renumérotation des valeurs existantes. GLOBAL_KEEP : unicité plateforme conservée sous réserve de revue. BOUNDARY_REVIEW : vérifier distinction plateforme/membership et migration. PARENT_KEEP_REVIEW : clé parent ou relation à conserver tant que son propriétaire et ses FK sont garantis ; ne pas ajouter tenant aveuglément. Ces dispositions sont des hypothèses de migration et non des modifications déjà appliquées. Préserver les conditions d'index partiels, nullabilité et sémantique métier existantes : le journal ne restitue pas les prédicats complets des index ; récupérer les définitions exactes via pg_get_indexdef/pg_get_constraintdef dans la prochaine recette CI. Pour les références fiscales, validation métier avant tout changement. Les clés primaires restent globalement uniques.

| Modèle | Nom DB | Colonnes observées | Disposition |
|---|---|---|---|
| `auth.Group` | `auth_group_name_key` | `name` | GLOBAL_KEEP |
| `auth.Group_permissions` | `auth_group_permissions_group_id_permission_id_0cd325b0_uniq` | `group_id`, `permission_id` | GLOBAL_KEEP |
| `auth.Permission` | `auth_permission_content_type_id_codename_01ab375a_uniq` | `content_type_id`, `codename` | GLOBAL_KEEP |
| `auth.User` | `auth_user_username_key` | `username` | GLOBAL_KEEP |
| `auth.User_groups` | `auth_user_groups_user_id_group_id_94350c0c_uniq` | `user_id`, `group_id` | BOUNDARY_REVIEW |
| `auth.User_user_permissions` | `auth_user_user_permissions_user_id_permission_id_14a6b632_uniq` | `user_id`, `permission_id` | BOUNDARY_REVIEW |
| `billing.BillingInstallmentAllocation` | `billing_billinginstallmentallocation_payment_id_key` | `payment_id` | PARENT_KEEP_REVIEW |
| `billing.BillingInvoice` | `billing_billinginvoice_document_instance_id_key` | `document_instance_id` | PARENT_KEEP_REVIEW |
| `billing.BillingInvoice` | `billing_billinginvoice_excess_receivable_id_key` | `excess_receivable_id` | PARENT_KEEP_REVIEW |
| `billing.BillingInvoice` | `billing_billinginvoice_number_key` | `number` | SCOPE_REVIEW |
| `billing.BillingInvoiceNumberingPolicy` | `billing_billinginvoicenumberingpolicy_source_kind_key` | `source_kind` | SCOPE_REVIEW |
| `billing.BillingInvoiceSettlement` | `billing_billinginvoicesettlement_invoice_id_key` | `invoice_id` | PARENT_KEEP_REVIEW |
| `billing.BillingInvoiceSettlement` | `billing_billinginvoicesettlement_payment_id_key` | `payment_id` | PARENT_KEEP_REVIEW |
| `billing.BillingRefundObligation` | `billing_billingrefundobligation_document_instance_id_key` | `document_instance_id` | PARENT_KEEP_REVIEW |
| `billing.BillingRefundObligation` | `billing_billingrefundobligation_invoice_id_key` | `invoice_id` | PARENT_KEEP_REVIEW |
| `cashbox.CashboxClosureAttempt` | `cashbox_closure_submission_idempotency_unique` | `session_id`, `submission_idempotency_key` | PARENT_KEEP_REVIEW |
| `cashbox.CashboxClosureValidation` | `cashbox_cashboxclosurevalidation_closure_attempt_id_key` | `closure_attempt_id` | PARENT_KEEP_REVIEW |
| `cashbox.CashboxOperatorAccount` | `cashbox_cashboxoperatoraccount_cash_account_id_key` | `cash_account_id` | PARENT_KEEP_REVIEW |
| `cashbox.CashboxOperatorAccount` | `cashbox_operator_account_scope_unique` | `operator_id`, `business_scope` | SCOPE_REVIEW |
| `cashbox.CashboxReopenEvent` | `cashbox_reopen_idempotency_unique` | `session_id`, `idempotency_key` | PARENT_KEEP_REVIEW |
| `cashbox.CashboxSession` | `cashbox_single_open_session_per_operator_and_account` | `operator_id`, `cash_account_id` | PARENT_KEEP_REVIEW |
| `contenttypes.ContentType` | `django_content_type_app_label_model_76bd3d3b_uniq` | `app_label`, `model` | GLOBAL_KEEP |
| `customers.Customer` | `customer_creation_operation_unique` | `idempotency_actor_id`, `idempotency_key` | SCOPE_REVIEW |
| `customers.Customer` | `customers_customer_public_reference_f4bdb733_uniq` | `public_reference` | SCOPE_REVIEW |
| `customers.CustomerContactPoint` | `customer_contact_point_one_primary_per_kind` | `customer_id`, `kind` | PARENT_KEEP_REVIEW |
| `customers.CustomerContactPoint` | `customer_contact_point_unique_value` | `customer_id`, `kind`, `value` | PARENT_KEEP_REVIEW |
| `documents.DocumentTemplate` | `documents_documenttemplate_code_key` | `code` | SCOPE_REVIEW |
| `documents.DocumentTemplateVersion` | `document_template_version_unique_per_template` | `template_id`, `version` | BOUNDARY_REVIEW |
| `documents.NumberingSequence` | `unique_brand_sequence_type_year` | `brand`, `sequence_type`, `year` | SCOPE_REVIEW |
| `finance.FinanceAccount` | `finance_account_scope_code_unique` | `business_scope`, `code` | SCOPE_REVIEW |
| `finance.FinancialCategory` | `finance_financialcategory_code_key` | `code` | SCOPE_REVIEW |
| `finance.FinancialJournalEntry` | `financial_journal_entry_counter_pair_direction_unique` | `reverses_transfer_reference`, `direction` | SCOPE_REVIEW |
| `finance.FinancialJournalEntry` | `financial_journal_entry_transfer_pair_direction_unique` | `transfer_reference`, `direction` | SCOPE_REVIEW |
| `hahitantsoa.HahitantsoaCommercialTerms` | `hahitantsoa_hahitantsoacommercialterms_key_key` | `key` | SCOPE_REVIEW |
| `hahitantsoa.HahitantsoaEventCloseout` | `hahitantsoa_hahitantsoaeventcloseout_event_draft_id_key` | `event_draft_id` | PARENT_KEEP_REVIEW |
| `hahitantsoa.HahitantsoaEventDraft` | `hahitantsoa_hahitantsoaeventdraft_public_reference_key` | `public_reference` | SCOPE_REVIEW |
| `hahitantsoa.HahitantsoaEventDraftAmendmentRequestLine` | `hahitantsoa_event_draft_amendment_request_line_unique_item` | `amendment_request_id`, `inventory_item_id` | PARENT_KEEP_REVIEW |
| `hahitantsoa.HahitantsoaEventDraftLine` | `hahitantsoa_event_draft_line_unique_item` | `event_draft_id`, `inventory_item_id` | PARENT_KEEP_REVIEW |
| `hahitantsoa.HahitantsoaVenueOccupancyLock` | `hahitantsoa_hahitantsoavenueoccupancylock_venue_key_key` | `venue_key` | SCOPE_REVIEW |
| `identity.ApplicationRole` | `identity_applicationrole_name_key` | `name` | SCOPE_REVIEW |
| `identity.ApplicationRole` | `identity_applicationrole_slug_key` | `slug` | SCOPE_REVIEW |
| `identity.UserRoleAssignment` | `unique_active_user_role` | `user_id`, `role_id` | SCOPE_REVIEW |
| `inventory.InventoryCautionRefundObligation` | `inventory_inventorycautionrefundobl_settlement_execution_id_key` | `settlement_execution_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryDamageLossExcessReceivable` | `inventory_inventorydamagelossexcess_settlement_execution_id_key` | `settlement_execution_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryDamageLossSettlement` | `inventory_inventorydamagelosssettlement_return_operation_id_key` | `return_operation_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryDamageLossSettlementExecution` | `inventory_inventorydamagelosssettlementexecut_settlement_id_key` | `settlement_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryReturnOperation` | `inventory_return_operation_hahitantsoa_idempotency_key_unique` | `hahitantsoa_event_draft_id`, `idempotency_key` | PARENT_KEEP_REVIEW |
| `inventory.InventoryReturnOperation` | `inventory_return_operation_titan_idempotency_key_unique` | `reservation_draft_id`, `idempotency_key` | PARENT_KEEP_REVIEW |
| `inventory.InventoryStockAlert` | `inventory_inventorystockalert_notification_id_key` | `notification_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryStockAlert` | `inventory_stock_alert_active_unique` | `inventory_item_id`, `recipient_id` | PARENT_KEEP_REVIEW |
| `inventory.InventoryStorageLocation` | `inventory_inventorystoragelocation_name_key` | `name` | SCOPE_REVIEW |
| `logistics.LogisticsEventItemLine` | `logistics_event_item_line_unique_item_per_event` | `logistics_event_id`, `inventory_item_id` | PARENT_KEEP_REVIEW |
| `logistics.TitanClosedDay` | `logistics_titanclosedday_date_key` | `date` | SCOPE_REVIEW |
| `material_package.MaterialPackageLine` | `material_package_line_item_unique` | `package_id`, `inventory_item_id` | PARENT_KEEP_REVIEW |
| `notifications.PaymentReminderDispatch` | `payment_reminder_hahitantsoa_key_unique` | `hahitantsoa_event_draft_id`, `reminder_key` | PARENT_KEEP_REVIEW |
| `notifications.PaymentReminderDispatch` | `payment_reminder_reservation_key_unique` | `reservation_draft_id`, `reminder_key` | PARENT_KEEP_REVIEW |
| `payments.Payment` | `payment_hahitantsoa_deposit_recording_idempotency_unique` | `hahitantsoa_event_draft_id`, `deposit_recording_idempotency_key` | PARENT_KEEP_REVIEW |
| `payments.Payment` | `payment_titan_deposit_recording_idempotency_unique` | `reservation_draft_id`, `deposit_recording_idempotency_key` | PARENT_KEEP_REVIEW |
| `payments.Payment` | `payments_payment_receipt_document_id_key` | `receipt_document_id` | PARENT_KEEP_REVIEW |
| `payments.PaymentReconciliationAllocation` | `payment_reconciliation_line_payment_unique` | `statement_line_id`, `payment_id` | PARENT_KEEP_REVIEW |
| `payments.PaymentReconciliationImport` | `payment_reconciliation_import_commit_key_unique` | `idempotency_key` | SCOPE_REVIEW |
| `payments.PaymentReconciliationImport` | `payment_reconciliation_import_fingerprint_unique` | `account_id`, `content_fingerprint` | PARENT_KEEP_REVIEW |
| `payments.PaymentReconciliationLine` | `payment_reconciliation_line_fingerprint_unique` | `account_id`, `fingerprint` | PARENT_KEEP_REVIEW |
| `procurement.PurchaseOrder` | `procurement_purchaseorder_reference_key` | `reference` | SCOPE_REVIEW |
| `reservations.ReservationCloseout` | `reservations_reservationcloseout_reservation_draft_id_key` | `reservation_draft_id` | PARENT_KEEP_REVIEW |
| `reservations.ReservationDraft` | `reservations_reservationdraft_public_reference_key` | `public_reference` | SCOPE_REVIEW |
| `reservations.ReservationDraftAmendment` | `reservation_draft_amendment_sequence_unique` | `reservation_draft_id`, `amendment_sequence` | PARENT_KEEP_REVIEW |
| `reservations.ReservationDraftLine` | `reservation_draft_line_unique_item` | `reservation_draft_id`, `inventory_item_id` | PARENT_KEEP_REVIEW |
| `reservations.ReservationWizardFile` | `wizard_file_operation_unique` | `session_id`, `client_file_key` | PARENT_KEEP_REVIEW |
| `reservations.ReservationWizardProformaOperation` | `wizard_proforma_operation_unique` | `session_id`, `client_key` | PARENT_KEEP_REVIEW |
| `reservations.ReservationWizardSession` | `wizard_owner_client_key_unique` | `owner_id`, `client_key` | SCOPE_REVIEW |

## Relations à contrôler

Les relations listées sont les 268 champs relationnels concrets du registre et non un décompte des contraintes FK physiques. Les attributions user sont des références d'identité globale ; elles n'autorisent pas l'accès aux objets d'autres entreprises. Pour les relations entre objets privés, vérifier ownership des deux côtés, y compris bulk, admin et workers. Pour SPLIT, définir précisément la cible autorisée (catalogue global immuable ou même tenant). Les références polymorphes, JSON, chaînes de chemins, caches, queues et fichiers ne sont pas couvertes par cet inventaire : poursuivre TS-000/004A. Des relations facultatives n'autorisent pas un tenant implicite.

| Modèle | Relations observées (champ → cible) |
|---|---|
| `admin.LogEntry` | `user` → `auth.User` ; `content_type` → `contenttypes.ContentType` |
| `audit.AuditEvent` | `actor` → `auth.User` |
| `auth.Group_permissions` | `group` → `auth.Group` ; `permission` → `auth.Permission` |
| `auth.Permission` | `content_type` → `contenttypes.ContentType` |
| `auth.User_groups` | `user` → `auth.User` ; `group` → `auth.Group` |
| `auth.User_user_permissions` | `user` → `auth.User` ; `permission` → `auth.Permission` |
| `billing.BillingCreditNote` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `invoice` → `billing.BillingInvoice` ; `applied_by` → `auth.User` |
| `billing.BillingInstallmentAllocation` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `installment` → `billing.BillingInvoiceInstallment` ; `payment` → `payments.Payment` ; `allocated_by` → `auth.User` |
| `billing.BillingInvoice` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `excess_receivable` → `inventory.InventoryDamageLossExcessReceivable` ; `document_instance` → `documents.DocumentInstance` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `settled_by` → `auth.User` |
| `billing.BillingInvoiceInstallment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `invoice` → `billing.BillingInvoice` |
| `billing.BillingInvoiceSettlement` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `invoice` → `billing.BillingInvoice` ; `payment` → `payments.Payment` ; `settled_by` → `auth.User` |
| `billing.BillingRefundObligation` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `invoice` → `billing.BillingInvoice` ; `document_instance` → `documents.DocumentInstance` ; `executed_by` → `auth.User` |
| `blacklist.BlacklistedIntervenant` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `cashbox.CashboxClosureAttempt` | `session` → `cashbox.CashboxSession` ; `submitted_by` → `auth.User` ; `validated_by` → `auth.User` |
| `cashbox.CashboxClosureValidation` | `closure_attempt` → `cashbox.CashboxClosureAttempt` ; `validated_by` → `auth.User` |
| `cashbox.CashboxMovement` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `session` → `cashbox.CashboxSession` ; `payment` → `payments.Payment` ; `billing_invoice` → `billing.BillingInvoice` ; `billing_refund_obligation` → `billing.BillingRefundObligation` ; `moved_by` → `auth.User` |
| `cashbox.CashboxOperatorAccount` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `operator` → `auth.User` ; `cash_account` → `finance.FinanceAccount` |
| `cashbox.CashboxReopenEvent` | `session` → `cashbox.CashboxSession` ; `closure_attempt` → `cashbox.CashboxClosureAttempt` ; `reopened_by` → `auth.User` |
| `cashbox.CashboxSession` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `cash_account` → `finance.FinanceAccount` ; `operator` → `auth.User` ; `opened_by` → `auth.User` ; `closed_by` → `auth.User` |
| `customers.Customer` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `prospect_follow_up_owner` → `auth.User` ; `idempotency_actor` → `auth.User` |
| `customers.CustomerContactPoint` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` |
| `customers.DesiredDateWaitlistEntry` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` ; `responsible` → `auth.User` |
| `documents.DocumentInstance` | `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `customer` → `customers.Customer` ; `bank_profile` → `finance.FinanceBankProfile` ; `prepared_by` → `auth.User` ; `voided_by` → `auth.User` |
| `documents.DocumentTemplateVersion` | `template` → `documents.DocumentTemplate` |
| `documents.NumberingSequence` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `documents.UploadedAttachment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` |
| `excel_import.ImportJob` | `created_by` → `auth.User` |
| `finance.FinanceAccount` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `finance.FinanceBankProfile` | `account` → `finance.FinanceAccount` |
| `finance.FinancialJournalEntry` | `account` → `finance.FinanceAccount` ; `category` → `finance.FinancialCategory` ; `payment` → `payments.Payment` ; `billing_invoice` → `billing.BillingInvoice` ; `billing_refund_obligation` → `billing.BillingRefundObligation` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `recorded_by` → `auth.User` |
| `hahitantsoa.HahitantsoaCommercialTerms` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `hahitantsoa.HahitantsoaEventCloseout` | `event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `closed_by` → `auth.User` |
| `hahitantsoa.HahitantsoaEventDraft` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` ; `contract_signed_by` → `auth.User` ; `required_deposit_received_by` → `auth.User` ; `confirmed_by` → `auth.User` ; `cancelled_by` → `auth.User` |
| `hahitantsoa.HahitantsoaEventDraftAmendmentRequest` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `applied_by` → `auth.User` |
| `hahitantsoa.HahitantsoaEventDraftAmendmentRequestLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `amendment_request` → `hahitantsoa.HahitantsoaEventDraftAmendmentRequest` ; `inventory_item` → `inventory.InventoryItem` |
| `hahitantsoa.HahitantsoaEventDraftLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `inventory_item` → `inventory.InventoryItem` |
| `hahitantsoa.HahitantsoaService` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `hahitantsoa.HahitantsoaVenue` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `hr_payroll.AdvanceRequest` | `employee` → `hr_payroll.Employee` |
| `hr_payroll.LeaveRequest` | `employee` → `hr_payroll.Employee` |
| `hr_payroll.PaySlip` | `employee` → `hr_payroll.Employee` ; `payroll_rule_set` → `hr_payroll.PayrollRuleSet` |
| `hr_payroll.PayrollRuleSet` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `identity.ApplicationRole` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `identity.UserDeviceSession` | `user` → `auth.User` ; `revoked_by` → `auth.User` |
| `identity.UserRoleAssignment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `user` → `auth.User` ; `role` → `identity.ApplicationRole` ; `assigned_by` → `auth.User` |
| `inventory.InventoryAvailability` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `inventory_item` → `inventory.InventoryItem` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` |
| `inventory.InventoryCautionRefundObligation` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `settlement_execution` → `inventory.InventoryDamageLossSettlementExecution` |
| `inventory.InventoryDamageLossExcessReceivable` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `settlement_execution` → `inventory.InventoryDamageLossSettlementExecution` |
| `inventory.InventoryDamageLossSettlement` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `return_operation` → `inventory.InventoryReturnOperation` ; `document_instance` → `documents.DocumentInstance` ; `validated_by` → `auth.User` |
| `inventory.InventoryDamageLossSettlementExecution` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `settlement` → `inventory.InventoryDamageLossSettlement` ; `executed_by` → `auth.User` |
| `inventory.InventoryDamageLossSettlementLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `settlement` → `inventory.InventoryDamageLossSettlement` ; `return_operation_line` → `inventory.InventoryReturnOperationLine` |
| `inventory.InventoryItem` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `inventory.InventoryReturnOperation` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `logistics_event` → `logistics.LogisticsEvent` ; `document_instance` → `documents.DocumentInstance` ; `validated_by` → `auth.User` |
| `inventory.InventoryReturnOperationLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `return_operation` → `inventory.InventoryReturnOperation` ; `inventory_item` → `inventory.InventoryItem` |
| `inventory.InventoryStockAlert` | `inventory_item` → `inventory.InventoryItem` ; `recipient` → `auth.User` ; `notification` → `notifications.SystemNotification` |
| `inventory.InventoryStockMovement` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `inventory_item` → `inventory.InventoryItem` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `storage_location` → `inventory.InventoryStorageLocation` ; `reservation_draft` → `reservations.ReservationDraft` ; `document_instance` → `documents.DocumentInstance` ; `return_operation` → `inventory.InventoryReturnOperation` ; `return_operation_line` → `inventory.InventoryReturnOperationLine` ; `validated_by` → `auth.User` |
| `inventory.InventoryStorageLocation` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `logistics.LogisticsEvent` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `signed_by` → `auth.User` |
| `logistics.LogisticsEventItemLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `logistics_event` → `logistics.LogisticsEvent` ; `inventory_item` → `inventory.InventoryItem` |
| `logistics.TitanClosedDay` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `material_package.MaterialPackage` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `material_package.MaterialPackageLine` | `package` → `material_package.MaterialPackage` ; `inventory_item` → `inventory.InventoryItem` |
| `notifications.BugReport` | `reporter` → `auth.User` |
| `notifications.PaymentReminderDispatch` | `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `prepared_by` → `auth.User` |
| `notifications.SystemNotification` | `recipient` → `auth.User` |
| `payments.Payment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `receipt_document` → `documents.DocumentInstance` ; `refund_obligation` → `inventory.InventoryCautionRefundObligation` ; `billing_refund_obligation` → `billing.BillingRefundObligation` ; `confirmed_by` → `auth.User` |
| `payments.PaymentReconciliationAllocation` | `statement_line` → `payments.PaymentReconciliationLine` ; `payment` → `payments.Payment` |
| `payments.PaymentReconciliationImport` | `account` → `finance.FinanceAccount` ; `committed_by` → `auth.User` ; `created_by` → `auth.User` |
| `payments.PaymentReconciliationLine` | `reconciliation_import` → `payments.PaymentReconciliationImport` ; `account` → `finance.FinanceAccount` ; `committed_by` → `auth.User` |
| `procurement.PurchaseOrder` | `created_by` → `auth.User` ; `updated_by` → `auth.User` |
| `procurement.QuickExpense` | `recorded_by` → `auth.User` |
| `reservations.ReservationCloseout` | `reservation_draft` → `reservations.ReservationDraft` ; `closed_by` → `auth.User` |
| `reservations.ReservationDraft` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` ; `contract_signed_by` → `auth.User` ; `required_deposit_received_by` → `auth.User` ; `confirmed_by` → `auth.User` ; `cancelled_by` → `auth.User` ; `discount_applied_by` → `auth.User` |
| `reservations.ReservationDraftAmendment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `reservation_draft` → `reservations.ReservationDraft` ; `applied_by` → `auth.User` |
| `reservations.ReservationDraftLine` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `reservation_draft` → `reservations.ReservationDraft` ; `inventory_item` → `inventory.InventoryItem` |
| `reservations.ReservationWizardFile` | `session` → `reservations.ReservationWizardSession` ; `promoted_attachment` → `documents.UploadedAttachment` |
| `reservations.ReservationWizardProformaOperation` | `session` → `reservations.ReservationWizardSession` ; `document` → `documents.DocumentInstance` |
| `reservations.ReservationWizardSession` | `owner` → `auth.User` ; `customer` → `customers.Customer` ; `reservation_draft` → `reservations.ReservationDraft` ; `hahitantsoa_event_draft` → `hahitantsoa.HahitantsoaEventDraft` ; `discharge` → `documents.DocumentInstance` ; `proforma` → `documents.DocumentInstance` |
| `visits.VisitAppointment` | `created_by` → `auth.User` ; `updated_by` → `auth.User` ; `customer` → `customers.Customer` ; `responsible` → `auth.User` |

## Conditions de sortie et prochaines actions

1. Revue indépendante de la classification, de la stratégie d'identité et des clés ; identifier les propriétaires métier, dont la numérotation et les rôles. Comparer aux décisions acceptées, notamment DEC-008/009 et ADR-011. Aucun tenant initial ni appartenance de production inventée.
2. Compléter inventaire de contraintes SQL et politiques RLS (rôle app non-owner réel, pg_class, pg_policies, index partiels), migrations et ressources non relationnelles ; documentation de l'état réel distinct de la cible. PostgreSQL [RLS](https://www.postgresql.org/docs/18/ddl-rowsecurity.html), [Django contraintes](https://docs.djangoproject.com/en/5.2/ref/models/constraints/), [OWASP multi-tenant](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html).
3. G0 : baseline WSL/navigateur et revue ADR toujours nécessaires. TS-004A est avancé, pas DONE. TS-004B reste bloqué par G0 ; ne pas migrer ni activer SaaS sur le seul résultat de ce rapport.

## Clarification de l'organisation actuelle

Ergon est le seul tenant initial confirmé par le responsable. Titan/Hahitantsoa ne sont pas des tenants ; les 89 modèles restent classifiés par propriétaire entreprise ou plateforme. Voir [règle employé V1 et conditions de migration](09_TS004_TENANT_MODEL_INVENTORY.md#clarification-métier-du-responsable--3-décembre-2026). Les tests inter-entreprises doivent utiliser un deuxième tenant synthétique, pas les deux activités actuelles. Aucun changement du schéma existant.
