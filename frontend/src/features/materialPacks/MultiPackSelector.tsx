import { useMemo } from "react";
import type { MaterialPackage } from "../../types";
import {
  expandPackageDemand,
  findInsufficientPackageComponent,
  type SelectedPackageRef,
} from "../../prototype/reservationPackageCapacity";

export type MultiPackCatalogEntry = {
  id: string;
  name: string;
  available: number;
  quantitative?: boolean;
};

export interface MultiPackSelectorProps {
  packages: readonly MaterialPackage[];
  selectedPackages: readonly SelectedPackageRef[];
  individualMaterials: readonly { id: string; quantity: number }[];
  catalog: readonly MultiPackCatalogEntry[];
  onChange: (next: SelectedPackageRef[]) => void;
  onFeedback?: (message: string | null) => void;
}

export function MultiPackSelector({
  packages,
  selectedPackages,
  individualMaterials,
  catalog,
  onChange,
  onFeedback,
}: MultiPackSelectorProps) {
  const catalogById = useMemo(
    () => new Map(catalog.map((item) => [item.id, item])),
    [catalog],
  );
  const packagesById = useMemo(
    () => new Map(packages.map((pkg) => [pkg.id, pkg])),
    [packages],
  );
  const selectedById = useMemo(
    () => new Map(selectedPackages.map((sel) => [sel.package_id, sel.quantity])),
    [selectedPackages],
  );

  const isQuantitative = useMemo(
    () => catalog.some((item) => item.quantitative),
    [catalog],
  );

  const aggregated = useMemo(() => {
    const activeSelections = selectedPackages
      .map((sel) => {
        const pkg = packagesById.get(sel.package_id);
        return pkg && sel.quantity > 0 ? { quantity: sel.quantity, lines: pkg.lines } : null;
      })
      .filter((entry): entry is { quantity: number; lines: MaterialPackage["lines"] } => entry !== null);
    return expandPackageDemand(activeSelections, individualMaterials);
  }, [selectedPackages, packagesById, individualMaterials]);

  const packSubtotal = useMemo(
    () =>
      selectedPackages.reduce((sum, sel) => {
        const pkg = packagesById.get(sel.package_id);
        return pkg ? sum + pkg.price * sel.quantity : sum;
      }, 0),
    [selectedPackages, packagesById],
  );

  function tryApply(next: SelectedPackageRef[]) {
    if (isQuantitative) {
      const activeSelections = next
        .map((sel) => {
          const pkg = packagesById.get(sel.package_id);
          return pkg && sel.quantity > 0 ? { quantity: sel.quantity, lines: pkg.lines } : null;
        })
        .filter((entry): entry is { quantity: number; lines: MaterialPackage["lines"] } => entry !== null);
      const demand = expandPackageDemand(activeSelections, individualMaterials);
      const unavailable = findInsufficientPackageComponent(demand, catalog);
      if (unavailable) {
        const itemName = catalogById.get(unavailable.id)?.name ?? unavailable.id;
        onFeedback?.(
          `${itemName} : ${unavailable.quantity} requis, ${unavailable.available} disponible(s).`,
        );
        return;
      }
    }
    onFeedback?.(null);
    onChange(next.filter((sel) => sel.quantity > 0));
  }

  function setQuantity(packageId: string, quantity: number) {
    const safeQty = Math.max(0, Math.floor(Number.isFinite(quantity) ? quantity : 0));
    const exists = selectedById.has(packageId);
    const next = exists
      ? selectedPackages.map((sel) =>
          sel.package_id === packageId ? { ...sel, quantity: safeQty } : sel,
        )
      : [...selectedPackages, { package_id: packageId, quantity: safeQty }];
    tryApply(next);
  }

  if (packages.length === 0) return null;

  return (
    <section
      className="mb-5 rounded-xl border border-indigo-200 bg-indigo-50/40 p-4"
      data-testid="multi-pack-selector"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="text-sm font-bold text-indigo-950">Packs matériels (sélection multiple)</h4>
          <p className="text-xs text-slate-600">
            Ajoutez un ou plusieurs packs et ajustez leurs quantités. Les composants inclus sont agrégés sans double facturation.
          </p>
        </div>
        {selectedPackages.length > 0 && (
          <span className="rounded-full bg-indigo-100 px-3 py-1 text-xs font-bold text-indigo-900">
            Sous-total packs : {packSubtotal.toLocaleString("fr-FR")} Ar
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {packages.map((pkg) => {
          const qty = selectedById.get(pkg.id) ?? 0;
          return (
            <div
              key={pkg.id}
              data-testid={`pack-card-${pkg.id}`}
              className={`rounded-xl border bg-white p-3 transition-colors ${
                qty > 0 ? "border-indigo-500 ring-1 ring-indigo-200" : "border-slate-200"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h5 className="text-sm font-bold text-slate-800">{pkg.name}</h5>
                  {pkg.description && (
                    <p className="mt-0.5 text-xs text-slate-500">{pkg.description}</p>
                  )}
                </div>
                <span className="shrink-0 rounded bg-indigo-50 px-2 py-0.5 text-xs font-bold text-indigo-800">
                  {pkg.price.toLocaleString("fr-FR")} Ar
                </span>
              </div>
              <ul className="mt-2 space-y-0.5 text-[11px] text-slate-600">
                {pkg.lines.map((line) => (
                  <li key={`${pkg.id}-${line.inventory_item}`}>
                    {line.quantity} × {line.inventory_item_name || catalogById.get(line.inventory_item)?.name || "Article"}
                  </li>
                ))}
              </ul>
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                {qty === 0 ? (
                  <button
                    type="button"
                    className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
                    onClick={() => setQuantity(pkg.id, 1)}
                  >
                    Ajouter {pkg.name}
                  </button>
                ) : (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      aria-label={`Diminuer ${pkg.name}`}
                      className="h-7 w-7 rounded border border-slate-300 text-sm font-bold text-slate-700 hover:bg-slate-100"
                      onClick={() => setQuantity(pkg.id, qty - 1)}
                    >
                      -
                    </button>
                    <input
                      type="number"
                      min={1}
                      step={1}
                      aria-label={`Quantité du pack ${pkg.name}`}
                      value={qty}
                      onChange={(event) => setQuantity(pkg.id, Number(event.target.value))}
                      className="w-16 rounded border border-slate-300 px-2 py-1 text-center text-xs font-semibold"
                    />
                    <button
                      type="button"
                      aria-label={`Augmenter ${pkg.name}`}
                      className="h-7 w-7 rounded border border-slate-300 text-sm font-bold text-slate-700 hover:bg-slate-100"
                      onClick={() => setQuantity(pkg.id, qty + 1)}
                    >
                      +
                    </button>
                    <button
                      type="button"
                      className="ml-2 text-xs font-semibold text-rose-600 hover:text-rose-800"
                      onClick={() => setQuantity(pkg.id, 0)}
                    >
                      Retirer
                    </button>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {selectedPackages.length > 0 && aggregated.length > 0 && (
        <div className="mt-3 rounded-lg border border-indigo-100 bg-white p-3 text-xs">
          <div className="mb-1 font-semibold text-slate-700">
            Demande opérationnelle agrégée (packs + articles individuels)
          </div>
          <div className="flex flex-wrap gap-2">
            {aggregated.map((entry) => {
              const item = catalogById.get(entry.id);
              const available = item?.available;
              return (
                <span
                  key={entry.id}
                  className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2.5 py-1 font-medium text-slate-700"
                >
                  {item?.name ?? entry.id} : {entry.quantity}
                  {typeof available === "number" && (
                    <span className="text-slate-500">/ {available} dispo</span>
                  )}
                </span>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
