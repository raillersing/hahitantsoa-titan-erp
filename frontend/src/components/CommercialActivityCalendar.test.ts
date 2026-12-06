import { describe, expect, it } from "vitest";
import { activityDate, aggregateActivity, aggregateDossierMilestones, aggregateExpiredProformas, aggregateIssuedInvoices, aggregateRequests, hasDossierMilestoneData, summarizeActivity } from "./CommercialActivityCalendar";
import type { DocumentInstanceListItem, Payment } from "../types";

const doc = (overrides: Partial<DocumentInstanceListItem> = {}) => ({
  id: "d1", document_type: "proforma", business_scope: "titan",
  status: "issued", issued_at: "2026-12-05T21:30:00Z", ...overrides,
} as DocumentInstanceListItem);

const payment = (overrides: Partial<Payment> = {}) => ({
  id: "p1", reservation_draft: "r1", hahitantsoa_event_draft: null,
  payment_status: "reconciled", payment_kind: "balance", amount: "123.45",
  paid_at: "2026-12-05T21:30:00Z", ...overrides,
} as Payment);

describe("commercial activity calendar", () => {
  it("uses Madagascar local dates rather than UTC or document creation dates", () => {
    expect(activityDate("2026-12-05T21:30:00Z")).toBe("2026-12-06");
    expect(activityDate(null)).toBeNull();
    expect(activityDate("invalid")).toBeNull();
    const row = aggregateActivity([doc({ created_at: "2026-12-01T00:00:00Z" })], [payment()], "all").get("2026-12-06");
    expect(row).toEqual({ proformas: 1, transactions: 1, received: 12345, refunds: 0 });
  });

  it("deduplicates IDs, filters domains and excludes unfinished documents and payments", () => {
    const rows = aggregateActivity([
      doc(), doc(), doc({ id: "d2", status: "prepared" }),
      doc({ id: "d3", business_scope: "hahitantsoa" }),
      doc({ id: "d4", issued_at: null }),
    ], [
      payment(), payment(), payment({ id: "p2", payment_status: "pending" }),
      payment({ id: "p3", payment_kind: "refund", amount: "10.25" }),
      payment({ id: "p4", reservation_draft: null, hahitantsoa_event_draft: "h1" }),
      payment({ id: "p5", paid_at: null }),
    ], "titan");
    expect(rows.get("2026-12-06")).toEqual({ proformas: 1, transactions: 2, received: 12345, refunds: 1025 });
  });
});


it("includes both ends of custom ranges spanning calendar months", () => {
  const days = aggregateActivity([
    doc({ id: "a", issued_at: "2026-11-30T10:00:00Z" }),
    doc({ id: "b", issued_at: "2026-12-01T10:00:00Z" }),
    doc({ id: "c", issued_at: "2026-12-02T10:00:00Z" }),
  ], [
    payment({ id: "a", paid_at: "2026-11-30T10:00:00Z" }),
    payment({ id: "b", paid_at: "2026-12-01T10:00:00Z", payment_kind: "refund" }),
  ], "all");
  expect(summarizeActivity(days, "2026-11-30", "2026-12-01")).toEqual({
    proformas: 2, transactions: 2, received: 12345, refunds: 12345,
  });
  expect(summarizeActivity(days, "2026-12-01", "2026-12-01")).toEqual({
    proformas: 1, transactions: 1, received: 0, refunds: 12345,
  });
});


it("counts only explicitly recorded requests, once per dossier and by local day", () => {
  const titan = [
    { id: "a", proforma_requested_at: "2026-12-05T21:30:00Z" },
    { id: "a", proforma_requested_at: "2026-12-05T21:30:00Z" },
    { id: "draft", proforma_requested_at: null },
    { id: "historic" },
  ];
  const hahi = [{ id: "a", proforma_requested_at: "2026-12-06T09:00:00Z" }];
  expect(aggregateRequests(titan, hahi, "all").get("2026-12-06")).toBe(2);
  expect(aggregateRequests(titan, hahi, "titan").get("2026-12-06")).toBe(1);
  expect(aggregateRequests(titan, hahi, "hahitantsoa").get("2026-12-06")).toBe(1);
  expect(aggregateRequests(titan, hahi, "all").has("2026-12-05")).toBe(false);
});

it("counts final invoice PDFs by Madagascar date and scope without counting drafts or duplicate IDs", () => {
  const invoice = (overrides: Partial<DocumentInstanceListItem> = {}) => doc({
    document_type: "invoice", template_key: "titan.invoice.v1", status: "generated",
    pdf_generated_at: "2026-12-05T21:30:00Z", issued_at: null, ...overrides,
  });
  const documents = [
    invoice(), invoice(),
    invoice({ id: "h", business_scope: "hahitantsoa", template_key: "hahitantsoa.invoice.v1", status: "issued" }),
    invoice({ id: "draft", status: "prepared" }),
    invoice({ id: "voided", status: "voided" }),
    invoice({ id: "html-only", pdf_generated_at: null }),
    invoice({ id: "other", template_key: "other.invoice.v1" }),
    invoice({ id: "earlier", pdf_generated_at: "2026-12-05T18:00:00Z" }),
    doc({ id: "quote" }),
  ];
  const all = aggregateIssuedInvoices(documents, "all");
  expect(all.get("2026-12-06")).toBe(2);
  expect(all.get("2026-12-05")).toBe(1);
  expect(aggregateIssuedInvoices(documents, "titan").get("2026-12-06")).toBe(1);
  expect(aggregateIssuedInvoices(documents, "hahitantsoa").get("2026-12-06")).toBe(1);
});

it("counts recorded signatures and confirmations once per dossier and scope on their local dates", () => {
  const titan = [
    { id: "a", contract_signed_at: "2026-12-05T21:30:00Z", confirmed_at: "2026-12-06T21:30:00Z" },
    { id: "a", contract_signed_at: "2026-12-05T21:30:00Z", confirmed_at: "2026-12-06T21:30:00Z" },
    { id: "missing", contract_signed_at: null, confirmed_at: null },
  ];
  const hahi = [{ id: "a", contract_signed_at: "2026-12-06T08:00:00Z", confirmed_at: null }];
  expect(aggregateDossierMilestones(titan, hahi, "all", "contract_signed_at").get("2026-12-06")).toBe(2);
  expect(aggregateDossierMilestones(titan, hahi, "titan", "confirmed_at").get("2026-12-07")).toBe(1);
  expect(aggregateDossierMilestones(titan, hahi, "hahitantsoa", "confirmed_at").size).toBe(0);
});

it("counts elapsed validity of issued non-voided proformas without treating future validity as expired", () => {
  const expiry = "2026-12-05T21:30:00Z";
  const docs = [
    doc({ valid_until: expiry }), doc({ valid_until: expiry }),
    doc({ id: "h", business_scope: "hahitantsoa", valid_until: expiry }),
    doc({ id: "future", valid_until: "2026-12-09T00:00:00Z" }),
    doc({ id: "draft", status: "prepared", valid_until: expiry }),
    doc({ id: "voided", status: "voided", valid_until: expiry }),
    doc({ id: "unknown", valid_until: null }),
    doc({ id: "not-issued", issued_at: null, valid_until: expiry }),
  ];
  const now = new Date("2026-12-06T12:00:00Z");
  expect(aggregateExpiredProformas(docs, "all", now).get("2026-12-06")).toBe(2);
  expect(aggregateExpiredProformas(docs, "titan", now).get("2026-12-06")).toBe(1);
  expect(aggregateExpiredProformas(docs, "all", new Date(expiry)).size).toBe(0);
});

it("distinguishes a genuine zero from missing or malformed milestone data", () => {
  const field = "proforma_requested_at";
  expect(hasDossierMilestoneData([], [], "all", field)).toBe(true);
  expect(hasDossierMilestoneData([{ id: "a", proforma_requested_at: null }], [], "all", field)).toBe(true);
  expect(hasDossierMilestoneData([{ id: "a" }], [], "all", field)).toBe(false);
  expect(hasDossierMilestoneData([{ id: "a", proforma_requested_at: "invalid" }], [], "all", field)).toBe(false);
  expect(hasDossierMilestoneData([{ id: "a", proforma_requested_at: "" }], [], "all", field)).toBe(false);
  expect(hasDossierMilestoneData(null, [], "all", field)).toBe(false);
});

it("requires data only from the selected scope and evaluates milestones independently", () => {
  const titan = [{ id: "a", contract_signed_at: null, confirmed_at: "2026-12-05T21:30:00Z" }];
  expect(hasDossierMilestoneData(titan, null, "titan", "contract_signed_at")).toBe(true);
  expect(hasDossierMilestoneData(titan, null, "titan", "confirmed_at")).toBe(true);
  expect(hasDossierMilestoneData(titan, null, "titan", "proforma_requested_at")).toBe(false);
  expect(hasDossierMilestoneData(titan, null, "all", "confirmed_at")).toBe(false);
  expect(hasDossierMilestoneData(null, [], "hahitantsoa", "proforma_requested_at")).toBe(true);
});
