type ComponentDemand = { id: string; quantity: number };
type PackageSelection = {
  quantity: number;
  lines: readonly { inventory_item: string; quantity: number }[];
};

export type SelectedPackageRef = {
  package_id: string;
  quantity: number;
};

export function expandPackageDemand(
  packages: readonly PackageSelection[],
  individual: readonly ComponentDemand[] = [],
): ComponentDemand[] {
  const totals = new Map<string, number>();
  const add = (id: string, quantity: number) => {
    totals.set(id, (totals.get(id) ?? 0) + quantity);
  };
  for (const line of individual) add(line.id, line.quantity);
  for (const selection of packages) {
    for (const component of selection.lines) {
      add(component.inventory_item, selection.quantity * component.quantity);
    }
  }
  return Array.from(totals, ([id, quantity]) => ({ id, quantity }));
}

export function findInsufficientPackageComponent(
  demand: readonly ComponentDemand[],
  catalogue: readonly { id: string; available: number }[],
) {
  const balances = new Map(catalogue.map(item => [item.id, item.available]));
  for (const component of demand) {
    const available = balances.get(component.id) ?? 0;
    if (component.quantity > available) return { ...component, available };
  }
  return undefined;
}

export function computeMultiPackPricing({
  selectedPackages,
  packages,
  individualMaterials,
}: {
  selectedPackages: readonly SelectedPackageRef[];
  packages: readonly {
    id: string;
    price: number;
    lines: readonly { inventory_item: string; quantity: number }[];
  }[];
  individualMaterials: readonly { id: string; price: number; quantity: number }[];
}) {
  const byId = new Map(packages.map(pkg => [pkg.id, pkg]));
  let packageSubtotal = 0;
  const activeSelections: PackageSelection[] = [];
  for (const sel of selectedPackages) {
    if (sel.quantity <= 0) continue;
    const pkg = byId.get(sel.package_id);
    if (!pkg) continue;
    packageSubtotal += pkg.price * sel.quantity;
    activeSelections.push({ quantity: sel.quantity, lines: pkg.lines });
  }
  const complementarySubtotal = individualMaterials.reduce(
    (sum, item) => sum + item.price * item.quantity,
    0,
  );
  const aggregatedDemand = expandPackageDemand(
    activeSelections,
    individualMaterials.map(item => ({ id: item.id, quantity: item.quantity })),
  );
  return {
    packageSubtotal,
    complementarySubtotal,
    materialsTotal: packageSubtotal + complementarySubtotal,
    aggregatedDemand,
  };
}
