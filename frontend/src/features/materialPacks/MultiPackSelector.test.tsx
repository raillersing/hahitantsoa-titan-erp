import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { MaterialPackage } from "../../types";
import { MultiPackSelector } from "./MultiPackSelector";

const packs: MaterialPackage[] = [
  {
    id: "pack-a",
    name: "Pack Mariage",
    description: "50 chaises",
    price: 10000,
    is_active: true,
    lines: [
      { id: "l1", inventory_item: "chair", inventory_item_name: "Chaise", quantity: 50, created_at: "" },
    ],
    created_at: "",
    updated_at: "",
  },
  {
    id: "pack-b",
    name: "Pack Gala",
    description: "100 chaises",
    price: 25000,
    is_active: true,
    lines: [
      { id: "l2", inventory_item: "chair", inventory_item_name: "Chaise", quantity: 100, created_at: "" },
    ],
    created_at: "",
    updated_at: "",
  },
];

describe("MultiPackSelector", () => {
  it("adds multiple packs, aggregates shared components, and blocks over-allocation", () => {
    const onChange = vi.fn();
    const onFeedback = vi.fn();
    const { rerender } = render(
      <MultiPackSelector
        packages={packs}
        selectedPackages={[]}
        individualMaterials={[{ id: "chair", quantity: 100 }]}
        catalog={[{ id: "chair", name: "Chaise", available: 500, quantitative: true }]}
        onChange={onChange}
        onFeedback={onFeedback}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Ajouter Pack Mariage" }));
    expect(onChange).toHaveBeenLastCalledWith([{ package_id: "pack-a", quantity: 1 }]);

    rerender(
      <MultiPackSelector
        packages={packs}
        selectedPackages={[
          { package_id: "pack-a", quantity: 4 },
          { package_id: "pack-b", quantity: 2 },
        ]}
        individualMaterials={[{ id: "chair", quantity: 100 }]}
        catalog={[{ id: "chair", name: "Chaise", available: 500, quantitative: true }]}
        onChange={onChange}
        onFeedback={onFeedback}
      />,
    );

    // 4*50 + 2*100 + 100 = 500 / 500 dispo
    expect(screen.getByText(/Chaise : 500/)).toBeVisible();
    // 4*10000 + 2*25000 = 90 000 Ar
    expect(screen.getByText(/Sous-total packs : 90\s000 Ar/)).toBeVisible();

    // Increasing Pack Mariage to 5 would require 550 > 500 -> blocked!
    fireEvent.click(screen.getByRole("button", { name: "Augmenter Pack Mariage" }));
    expect(onFeedback).toHaveBeenLastCalledWith("Chaise : 550 requis, 500 disponible(s).");
  });
});
