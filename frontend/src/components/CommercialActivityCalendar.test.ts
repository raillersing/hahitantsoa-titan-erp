import { describe, expect, it } from "vitest";
import { activityDate, aggregateActivity, aggregateRequests, summarizeActivity } from "./CommercialActivityCalendar";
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
