type ComponentDemand = { id: string; quantity: number };
type PackageSelection = {
  quantity: number;
  lines: readonly { inventory_item: string; quantity: number }[];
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
