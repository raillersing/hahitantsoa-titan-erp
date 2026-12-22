import { useLiveRefresh } from "../useLiveRefresh";
import React, { useState, useEffect, useMemo } from "react";
import { createInventoryItem, createStockMovement, deleteInventoryItem, getInventoryItems, updateInventoryItem, ApiError } from "../api";
import type { InventoryItem } from "../types";
import { validateStockChange, getInventoryStock, normalizeInventorySearch, type PhysicalStockLabel } from "./inventoryStockUtils";
import { useTableSort, SortableHeader } from "./tableSortUtils";

/** Display-friendly shape that maps from the real InventoryItem API type. */
interface DisplayItem {
  id: string;
  name: string;
  kind: InventoryItem["kind"];
  type: "Location" | "Consommable" | "Uniforme";
  category: string;
  totalStock: number;
  availableStock: number;
  reservedStock: number;
  outStock: number;
  expectedReturnStock: number;
  brokenLostStock: number;
  purchasePrice: number;
  unitPrice: number;
  breakagePrice: number;
  status: PhysicalStockLabel;
  availabilityBlocked: boolean;
  unavailablePhysicalStock: number;
  lowStockThreshold: number;
  isActive: boolean;
  imageUrl?: string;
  description?: string;
  code?: string;
}

type InventoryColumn =
  | "photo" | "type" | "category" | "purchase_price" | "rental_price"
  | "breakage_price" | "total" | "available" | "reserved" | "out"
  | "return" | "damaged" | "status";

const INVENTORY_COLUMN_OPTIONS: Array<{ key: InventoryColumn; label: string }> = [
  { key: "photo", label: "Photo" },
  { key: "type", label: "Type" },
  { key: "category", label: "Catégorie" },
  { key: "purchase_price", label: "Prix d'achat" },
  { key: "rental_price", label: "Prix de location" },
  { key: "breakage_price", label: "Prix de casse" },
  { key: "total", label: "Stock actuel" },
  { key: "available", label: "Disponible" },
  { key: "reserved", label: "Réservé" },
  { key: "out", label: "Sorti" },
  { key: "return", label: "Retour" },
  { key: "damaged", label: "Casse/perte" },
  { key: "status", label: "Statut" },
];

const DEFAULT_VISIBLE_COLUMNS: InventoryColumn[] = INVENTORY_COLUMN_OPTIONS.map(({ key }) => key);
const INVENTORY_COLUMNS_STORAGE_KEY = "titan.inventory.visible-columns.v1";

/** Map backend InventoryItem → DisplayItem using the imported inventory metadata. */
function toDisplayItem(item: InventoryItem): DisplayItem {
  const typeMap: Record<string, DisplayItem["type"]> = {
    material: "Location",
    article: "Consommable",
    material_pack: "Uniforme",
  };
  const stock = item.stock_summary;
  const physical = getInventoryStock(item);
  const reportedStock = stock?.reported_inventory_quantity ?? item.reported_inventory_quantity ?? 0;
  const totalStock = physical.current;
  const brokenLostStock = stock?.damaged_lost_stock ?? item.reported_damaged_quantity ?? 0;
  return {
    id: item.id,
    isActive: physical.active,
    name: item.name,
    kind: item.kind,
    type: typeMap[item.kind] ?? "Location",
    category: item.section || item.kind,
    totalStock,
    availableStock: physical.available,
    reservedStock: stock?.reserved_stock ?? 0,
    outStock: stock?.out_stock ?? 0,
    expectedReturnStock: stock?.return_stock ?? 0,
    brokenLostStock,
    purchasePrice: Number(item.purchase_price ?? 0),
    unitPrice: Number(item.rental_price ?? 0),
    breakagePrice: Number(item.breakage_price ?? 0),
    status: physical.label,
    availabilityBlocked: physical.blocked,
    unavailablePhysicalStock: physical.unavailablePhysical,
    lowStockThreshold: physical.threshold,
    imageUrl: item.image_url || "",
    description: item.description,
    code: item.code,
  };
}

async function loadManagedInventory(signal?: AbortSignal): Promise<InventoryItem[]> {
  try {
    return await getInventoryItems(signal, true);
  } catch (error) {
    if (error instanceof ApiError && error.status === 403) return getInventoryItems(signal);
    throw error;
  }
}

export default function InventoryManagementPage({ onNavigate }: { onNavigate: (scope: any, param?: string) => void }) {
  const [filter, setFilter] = useState("Tous");
  const [searchQuery, setSearchQuery] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [columnsOpen, setColumnsOpen] = useState(false);
  const [visibleColumns, setVisibleColumns] = useState<InventoryColumn[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(INVENTORY_COLUMNS_STORAGE_KEY) || "null");
      return Array.isArray(saved) ? saved : DEFAULT_VISIBLE_COLUMNS;
    } catch {
      return DEFAULT_VISIBLE_COLUMNS;
    }
  });

  const isColumnVisible = (column: InventoryColumn) => visibleColumns.includes(column);
  const toggleColumn = (column: InventoryColumn) => {
    setVisibleColumns((current) => {
      const next = current.includes(column)
        ? current.filter((value) => value !== column)
        : [...current, column];
      localStorage.setItem(INVENTORY_COLUMNS_STORAGE_KEY, JSON.stringify(next));
      return next;
    });
  };
  const resetColumns = () => {
    setVisibleColumns(DEFAULT_VISIBLE_COLUMNS);
    localStorage.setItem(INVENTORY_COLUMNS_STORAGE_KEY, JSON.stringify(DEFAULT_VISIBLE_COLUMNS));
  };

  // Remote data state
  const [inventory, setInventory] = useState<DisplayItem[]>([]);
  const [stockRefreshRequired, setStockRefreshRequired] = useState(false);
  const refreshInventory = async () => {
    try {
      setInventory((await loadManagedInventory()).map(toDisplayItem));
      setStockRefreshRequired(false);
    } catch {
      setStockRefreshRequired(true);
      setToast("L’écriture est enregistrée. Actualisez l’inventaire avant une nouvelle modification du stock.");
    }
  };
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Modals state
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [formMode, setFormMode] = useState<"create" | "edit">("create");
  const [editForm, setEditForm] = useState<any>({});
  
  const [originalTotalStock, setOriginalTotalStock] = useState(0);
  const [stockChangeReason, setStockChangeReason] = useState("");
  const [stockError, setStockError] = useState("");
  const [isAdjustingStock, setIsAdjustingStock] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [stockConflict, setStockConflict] = useState(false);
  const [adjustItem, setAdjustItem] = useState<any>(null);
  const [stockDelta, setStockDelta] = useState(0);

  const [isDeleteOpen, setIsDeleteOpen] = useState(false);
  const [deleteItem, setDeleteItem] = useState<any>(null);

  // Fetch inventory from the real backend on mount
  useLiveRefresh(async (signal, background) => {
    try {
      const data = await loadManagedInventory(signal);
      if (signal.aborted) return;
      setInventory(data.map(toDisplayItem));
      setError(null);
    } catch (error) {
      if ((!signal.aborted || signal.reason?.name === "TimeoutError") && !background) setError(error instanceof Error ? error.message : "Chargement impossible.");
      throw error;
    } finally {
      if (!signal.aborted || signal.reason?.name === "TimeoutError") setLoading(false);
    }
  });

  useEffect(() => {
    if (toast) {
      const timer = setTimeout(() => setToast(null), 3000);
      return () => clearTimeout(timer);
    }
  }, [toast]);

  const totalRefs = inventory.length;
  const dispoRefs = inventory.filter((i) => i.availableStock > 0).length;
  const zeroStockRefs = totalRefs - dispoRefs;

  const kpiMetrics = {
    total: {
      units: inventory.reduce((acc, curr) => acc + curr.totalStock, 0),
      itemsCount: totalRefs,
    },
    dispo: {
      units: inventory.reduce((acc, curr) => acc + curr.availableStock, 0),
      itemsCount: dispoRefs,
      zeroStockCount: zeroStockRefs,
    },
    reserve: {
      units: inventory.reduce((acc, curr) => acc + curr.reservedStock, 0),
      itemsCount: inventory.filter((i) => i.reservedStock > 0).length,
    },
    sorti: {
      units: inventory.reduce((acc, curr) => acc + curr.outStock, 0),
      itemsCount: inventory.filter((i) => i.outStock > 0).length,
    },
    retour: {
      units: inventory.reduce((acc, curr) => acc + curr.expectedReturnStock, 0),
      itemsCount: inventory.filter((i) => i.expectedReturnStock > 0).length,
    },
    casse: {
      units: inventory.reduce((acc, curr) => acc + curr.brokenLostStock, 0),
      itemsCount: inventory.filter((i) => i.brokenLostStock > 0).length,
    },
  };

  const filterCounts: Record<string, number> = {
    Tous: inventory.length,
    Disponible: inventory.filter((i) => i.availableStock > 0).length,
    "Réservé": inventory.filter((i) => i.reservedStock > 0).length,
    Sorti: inventory.filter((i) => i.outStock > 0).length,
    "En retour": inventory.filter((i) => i.expectedReturnStock > 0).length,
    Inactifs: inventory.filter((i) => !i.isActive).length,
    Alertes: inventory.filter((i) => i.status === "Bas" || i.status === "Rupture").length,
  };

  const filteredData = inventory.filter(item => {
    let matchFilter = true;
    if (filter !== "Tous") {
      if (filter === "Inactifs" && item.isActive) matchFilter = false;
      if (filter === "Disponible" && item.availableStock <= 0) matchFilter = false;
      if (filter === "Réservé" && item.reservedStock <= 0) matchFilter = false;
      if (filter === "Sorti" && item.outStock <= 0) matchFilter = false;
      if (filter === "En retour" && item.expectedReturnStock <= 0) matchFilter = false;
      if (filter === "Alertes" && item.status !== "Bas" && item.status !== "Rupture") matchFilter = false;
    }

    let matchSearch = true;
    if (searchQuery.trim() !== "") {
      const query = normalizeInventorySearch(searchQuery);
      matchSearch = 
        normalizeInventorySearch(item.name).includes(query) ||
        normalizeInventorySearch(item.id).includes(query) ||
        normalizeInventorySearch(item.code || "").includes(query) ||
        normalizeInventorySearch(item.type).includes(query) ||
        normalizeInventorySearch(item.category).includes(query);
    }

    return matchFilter && matchSearch;
  });

  type InventorySortKey =
    | "name"
    | "type"
    | "category"
    | "purchasePrice"
    | "unitPrice"
    | "breakagePrice"
    | "totalStock"
    | "availableStock"
    | "reservedStock"
    | "outStock"
    | "expectedReturnStock"
    | "brokenLostStock"
    | "status";

  const { sortConfig, handleSort, resetSort, sortItems } = useTableSort<DisplayItem, InventorySortKey>({
    extractors: {
      status: (item) => (item.status === "Rupture" ? 0 : item.status === "Bas" ? 1 : 2),
    },
    tieBreaker: (a, b) => a.name.localeCompare(b.name, "fr", { numeric: true }),
  });

  const sortedData = useMemo(() => sortItems(filteredData), [sortItems, filteredData]);

  const handleOpenCreate = () => {
    setStockConflict(false);
    setFormMode("create");
    setEditForm({
      code: "",
      name: "",
      type: "Location",
      category: "",
      imageUrl: "",
      unitPrice: 0,
      purchasePrice: 0,
      breakagePrice: 0,
      totalStock: 0,
      availableStock: 0,
      reservedStock: 0,
      outStock: 0,
      expectedReturnStock: 0,
      brokenLostStock: 0,
      status: "OK",
      isActive: true, lowStockThreshold: 0, availabilityBlocked: false, unavailablePhysicalStock: 0
    });
    setOriginalTotalStock(0);
    setStockChangeReason("");
    setStockError("");
    setIsFormOpen(true);
  };

  const handleOpenEdit = (item: any) => {
    if (isSaving || stockRefreshRequired) return;
    setStockConflict(false);
    setFormMode("edit");
    setEditForm({ ...item });
    setOriginalTotalStock(item.totalStock);
    setStockChangeReason("");
    setStockError("");
    setIsFormOpen(true);
  };

  const handleSaveForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSaving || stockRefreshRequired || stockConflict) return;
    if (formMode === "edit" && editForm.totalStock !== originalTotalStock) {
      if (!stockChangeReason) {
        setStockError("Veuillez sélectionner un motif pour la modification du stock total.");
        return;
      }
      
      const validation = validateStockChange(editForm.totalStock, editForm.unavailablePhysicalStock, editForm.availabilityBlocked || !editForm.isActive);
      if (!validation.isValid) {
        setStockError(validation.error || "Stock invalide.");
        return;
      }
      editForm.availableStock = validation.newAvailable;
    }

    setIsSaving(true);
    let movementStarted = false;
    try {
      const kind: InventoryItem["kind"] = editForm.type === "Location" ? "material"
        : editForm.type === "Uniforme" ? "material_pack" : "article";

      const isBlob = typeof editForm.imageUrl === "string" && editForm.imageUrl.startsWith("blob:");
      const imageUrl = isBlob ? "" : (editForm.imageUrl || "");
      const payload = {
        name: editForm.name,
        kind,
        code: editForm.code || "",
        section: editForm.category || "",
        rental_price: String(editForm.unitPrice || 0),
        purchase_price: String(editForm.purchasePrice || 0),
        breakage_price: String(editForm.breakagePrice || 0),
        description: editForm.description || "",
        image_url: imageUrl,
        reported_inventory_quantity: formMode === "create" ? editForm.totalStock : undefined,
        is_active: formMode === "edit" ? editForm.isActive : true,
        low_stock_threshold: Number(editForm.lowStockThreshold ?? 0),
      };
      const saved = formMode === "create"
        ? await createInventoryItem(payload)
        : await updateInventoryItem(editForm.id, payload);
      if (formMode === "edit" && editForm.totalStock !== originalTotalStock) {
        const delta = editForm.totalStock - originalTotalStock;
        const movement: Parameters<typeof createStockMovement>[0] & { expected_current_stock: number } = {
          inventory_item: saved.id,
          movement_type: delta > 0 ? "adjustment_in" : "adjustment_out",
          direction: delta > 0 ? "inbound" : "outbound",
          quantity: Math.abs(delta),
          source_label: stockChangeReason,
          notes: stockChangeReason,
          expected_current_stock: originalTotalStock,
        };
        movementStarted = true;
        await createStockMovement(movement);
      }
      setInventory(prev => formMode === "create" ? [toDisplayItem(saved), ...prev]
        : prev.map(candidate => candidate.id === saved.id ? toDisplayItem(saved) : candidate));
      if (isBlob) {
        setToast((formMode === "create" ? "Article créé." : "Article mis à jour.") + " Note : l'image locale temporaire n'est pas persistée sur le serveur. Renseignez une URL pour conserver l'image.");
      } else {
        setToast(formMode === "create" ? "Article créé avec succès." : "Article mis à jour.");
      }
      setIsFormOpen(false);
      if (formMode === "edit" && editForm.totalStock !== originalTotalStock) await refreshInventory();
    } catch (err) {
      const message = movementStarted
        ? "La fiche est enregistrée, mais le résultat de l’ajustement du stock est incertain. Fermez et rouvrez le formulaire après actualisation pour vérifier le stock."
        : err instanceof ApiError ? err.message : "La sauvegarde de l'article a échoué.";
      setStockError(message);
      setToast(message);
      if (movementStarted) { setStockConflict(true); await refreshInventory(); }
    } finally {
      setIsSaving(false);
    }
  };

  const handleToggleStatus = async (item: any) => {
    const active = !item.isActive;
    try {
      const saved = await updateInventoryItem(item.id, { is_active: active });
      setInventory(prev => prev.map(i => i.id === item.id ? toDisplayItem(saved) : i));
      setToast(`L'article ${item.name} est maintenant ${active ? "actif" : "inactif"}.`);
    } catch (err) {
      setToast(err instanceof ApiError ? err.message : "Le changement de statut a échoué.");
    }
  };

  const handleOpenAdjustStock = (item: any) => {
    if (isSaving || stockRefreshRequired) return;
    setStockConflict(false);
    setStockChangeReason("");
    setStockError("");
    setAdjustItem(item);
    setStockDelta(0);
    setIsAdjustingStock(true);
  };

  const handleSaveStock = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!adjustItem || isSaving || stockRefreshRequired || stockConflict) return;
    
    if (!stockChangeReason) {
      setStockError("Veuillez sélectionner un motif pour la modification du stock total.");
      return;
    }

    const newTotal = adjustItem.totalStock + stockDelta;
    const validation = validateStockChange(newTotal, adjustItem.unavailablePhysicalStock, adjustItem.availabilityBlocked || !adjustItem.isActive);
    
    if (!validation.isValid) {
      setStockError(validation.error || "Stock invalide.");
      return;
    }

    setIsSaving(true);
    try {
      const movement: Parameters<typeof createStockMovement>[0] & { expected_current_stock: number } = {
        inventory_item: adjustItem.id,
        movement_type: stockDelta > 0 ? "adjustment_in" : "adjustment_out",
        direction: stockDelta > 0 ? "inbound" : "outbound",
        quantity: Math.abs(stockDelta),
        source_label: stockChangeReason,
        notes: stockChangeReason,
        expected_current_stock: adjustItem.totalStock,
      };
      await createStockMovement(movement);
      setToast(`Stock ajusté (${stockDelta > 0 ? '+' : ''}${stockDelta})`);
      setIsAdjustingStock(false);
      setStockDelta(0);
      setStockChangeReason("");
      await refreshInventory();
    } catch (err) {
      const message = "Le résultat de l’ajustement du stock est incertain. Fermez et rouvrez ce formulaire après actualisation pour vérifier le stock.";
      setStockError(message);
      setToast(message);
      setStockConflict(true);
      await refreshInventory();
    } finally {
      setIsSaving(false);
    }
  };

  const handleOpenDelete = (item: any) => {
    setDeleteItem(item);
    setIsDeleteOpen(true);
  };

  const handleConfirmDelete = async () => {
    if (!deleteItem || isSaving) return;
    setIsSaving(true);
    try {
      await deleteInventoryItem(deleteItem.id);
      setInventory(prev => prev.filter(i => i.id !== deleteItem.id));
      setToast(`L'article ${deleteItem.name} a été supprimé.`);
      setIsDeleteOpen(false);
    } catch (err) {
      setToast(err instanceof ApiError ? err.message : "La suppression de l'article a échoué.");
    } finally {
      setIsSaving(false);
    }
  };

  // ─── Loading / Error states ───────────────────────────────────────────
  if (loading) {
    return (
      <div className="space-y-6">
        <div className="bg-white rounded-xl shadow-sm border border-slate-200 p-12 flex flex-col items-center justify-center gap-4">
          <div className="w-10 h-10 border-4 border-tit-600 border-t-transparent rounded-full animate-spin" />
          <p className="text-sm text-slate-500 font-medium">Chargement de l'inventaire…</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-y-6">
        <div className="bg-white rounded-xl shadow-sm border border-rose-200 p-12 flex flex-col items-center justify-center gap-4">
          <i className="fas fa-exclamation-triangle text-4xl text-rose-400"></i>
          <p className="text-sm text-rose-600 font-medium text-center max-w-md">{error}</p>
          <button
            onClick={() => window.location.reload()}
            className="px-4 py-2 bg-tit-600 text-white text-sm font-bold rounded-lg hover:bg-tit-700"
          >
            Réessayer
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-6 gap-4">
        <div className="bg-white p-4 rounded-xl shadow-sm border border-slate-200">
          <div className="flex items-center justify-between">
            <p className="text-xs text-slate-500 font-bold uppercase tracking-wider">Total</p>
            <i className="fas fa-boxes text-slate-400 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-slate-800 mt-1">{kpiMetrics.total.units.toLocaleString()}</p>
          <p className="text-xs text-slate-500 mt-1 font-medium">
            {kpiMetrics.total.itemsCount} {kpiMetrics.total.itemsCount <= 1 ? "référence" : "références"}
          </p>
        </div>
        <div className="bg-emerald-50 p-4 rounded-xl shadow-sm border border-emerald-100">
          <div className="flex items-center justify-between">
            <p className="text-xs text-emerald-600 font-bold uppercase tracking-wider">Dispo</p>
            <i className="fas fa-check-circle text-emerald-500 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-emerald-700 mt-1">{kpiMetrics.dispo.units.toLocaleString()}</p>
          <p className="text-xs text-emerald-700 mt-1 font-medium">
            {kpiMetrics.dispo.itemsCount} réf. en stock
            {kpiMetrics.dispo.zeroStockCount > 0 && (
              <span className="text-emerald-600 font-normal ml-1">
                ({kpiMetrics.dispo.zeroStockCount} à 0)
              </span>
            )}
          </p>
        </div>
        <div className="bg-blue-50 p-4 rounded-xl shadow-sm border border-blue-100">
          <div className="flex items-center justify-between">
            <p className="text-xs text-blue-600 font-bold uppercase tracking-wider">Réservé</p>
            <i className="fas fa-calendar-check text-blue-500 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-blue-700 mt-1">{kpiMetrics.reserve.units.toLocaleString()}</p>
          <p className="text-xs text-blue-600 mt-1 font-medium">
            {kpiMetrics.reserve.itemsCount} {kpiMetrics.reserve.itemsCount <= 1 ? "réf. réservée" : "réf. réservées"}
          </p>
        </div>
        <div className="bg-purple-50 p-4 rounded-xl shadow-sm border border-purple-100">
          <div className="flex items-center justify-between">
            <p className="text-xs text-purple-600 font-bold uppercase tracking-wider">Sorti</p>
            <i className="fas fa-truck text-purple-500 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-purple-700 mt-1">{kpiMetrics.sorti.units.toLocaleString()}</p>
          <p className="text-xs text-purple-600 mt-1 font-medium">
            {kpiMetrics.sorti.itemsCount} {kpiMetrics.sorti.itemsCount <= 1 ? "réf. sortie" : "réf. sorties"}
          </p>
        </div>
        <div className="bg-amber-50 p-4 rounded-xl shadow-sm border border-amber-100">
          <div className="flex items-center justify-between">
            <p className="text-xs text-amber-600 font-bold uppercase tracking-wider">En retour</p>
            <i className="fas fa-undo text-amber-500 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-amber-700 mt-1">{kpiMetrics.retour.units.toLocaleString()}</p>
          <p className="text-xs text-amber-600 mt-1 font-medium">
            {kpiMetrics.retour.itemsCount} {kpiMetrics.retour.itemsCount <= 1 ? "réf. attendue" : "réf. attendues"}
          </p>
        </div>
        <div className="bg-red-50 p-4 rounded-xl shadow-sm border border-red-100">
          <div className="flex items-center justify-between">
            <p className="text-xs text-red-600 font-bold uppercase tracking-wider">Casse/Perte</p>
            <i className="fas fa-exclamation-triangle text-red-500 text-sm"></i>
          </div>
          <p className="text-2xl font-extrabold text-red-700 mt-1">{kpiMetrics.casse.units.toLocaleString()}</p>
          <p className="text-xs text-red-600 mt-1 font-medium">
            {kpiMetrics.casse.itemsCount} {kpiMetrics.casse.itemsCount <= 1 ? "réf. concernée" : "réf. concernées"}
          </p>
        </div>
      </div>

      <div className="bg-white rounded-xl shadow-sm border border-slate-200 overflow-hidden">
        <div className="p-4 border-b border-slate-200 flex items-center justify-between">
          <div className="flex gap-2 flex-wrap items-center flex-1">
            {["Tous", "Disponible", "Réservé", "Sorti", "En retour", "Alertes", "Inactifs"].map(f => (
              <button 
                key={f}
                onClick={() => setFilter(f)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-full transition-colors ${
                  filter === f
                    ? "bg-slate-800 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                <span>{f}</span>
                <span className={`text-xs px-1.5 py-0.5 rounded-full font-semibold ${
                  filter === f
                    ? "bg-slate-700 text-slate-200"
                    : "bg-slate-200 text-slate-700"
                }`}>
                  {filterCounts[f] ?? 0}
                </span>
              </button>
            ))}
            <div className="relative ml-2 flex-1 max-w-sm">
              <label htmlFor="search-inventory" className="sr-only">Rechercher un article</label>
              <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                <i className="fas fa-search text-slate-400"></i>
              </div>
              <input
                id="search-inventory"
                data-tutorial="inventory-search-input"
                type="text"
                role="searchbox"
                className="block w-full pl-10 pr-10 py-2 border border-slate-300 rounded-lg text-sm placeholder-slate-400 focus:outline-none focus:ring-1 focus:ring-tit-500 focus:border-tit-500"
                placeholder="Rechercher par nom, code, type ou catégorie…"
                value={searchQuery}
                onChange={e => setSearchQuery(e.target.value)}
              />
              {searchQuery && (
                <button
                  type="button"
                  className="absolute inset-y-0 right-0 pr-3 flex items-center text-slate-400 hover:text-slate-600"
                  onClick={() => setSearchQuery("")}
                  title="Effacer la recherche"
                  aria-label="Effacer la recherche"
                >
                  <i className="fas fa-times"></i>
                </button>
              )}
            </div>
          </div>
          <div className="relative ml-4 flex gap-2 items-center">
            {sortConfig.key && (
              <button
                type="button"
                onClick={resetSort}
                className="px-3 py-2 border border-tit-200 bg-tit-50 text-tit-700 text-xs font-bold rounded-lg hover:bg-tit-100 flex items-center gap-1.5 whitespace-nowrap"
                title="Réinitialiser l'ordre de tri"
                aria-label="Réinitialiser le tri"
              >
                <i className="fas fa-arrow-down-a-z text-xs"></i>
                <span>Tri actif</span>
                <i className="fas fa-times ml-0.5 text-tit-500 hover:text-tit-800"></i>
              </button>
            )}
            <button type="button" onClick={() => setColumnsOpen((open) => !open)} className="px-4 py-2 border border-slate-300 text-slate-700 text-sm font-bold rounded-lg hover:bg-slate-50 whitespace-nowrap">
              <i className="fas fa-table-columns mr-2"></i>Colonnes
            </button>
            <button onClick={handleOpenCreate} className="px-4 py-2 bg-tit-600 text-white text-sm font-bold rounded-lg shadow-sm hover:bg-tit-700 whitespace-nowrap">
              <i className="fas fa-plus mr-2"></i>Nouvel Article
            </button>
            {columnsOpen && (
              <div className="absolute right-0 top-12 z-20 w-64 rounded-xl border border-slate-200 bg-white p-4 shadow-xl" role="dialog" aria-label="Colonnes visibles">
                <div className="mb-3 flex items-center justify-between">
                  <p className="text-sm font-bold text-slate-800">Colonnes visibles</p>
                  <button type="button" onClick={resetColumns} className="text-xs font-semibold text-tit-600 hover:underline">Réinitialiser</button>
                </div>
                <div className="space-y-2">
                  {INVENTORY_COLUMN_OPTIONS.map((column) => (
                    <label key={column.key} className="flex items-center gap-2 text-sm text-slate-700">
                      <input type="checkbox" checked={isColumnVisible(column.key)} onChange={() => toggleColumn(column.key)} />
                      {column.label}
                    </label>
                  ))}
                </div>
                <p className="mt-3 text-[11px] text-slate-500">Article et Actions restent toujours visibles.</p>
              </div>
            )}
          </div>
        </div>
        <div className="overflow-x-auto">
          <p role="status" className="px-4 py-2 text-xs text-slate-600">
            {filteredData.length} résultat(s) · Filtre actif : {filter}
            {(filter !== "Tous" || searchQuery) && <button type="button" className="ml-3 underline" onClick={() => { setFilter("Tous"); setSearchQuery(""); }}>Effacer les filtres</button>}
          </p>
          <table className="w-full text-left border-collapse" data-tutorial="inventory-stock-levels">
            <thead>
              <tr className="bg-slate-50 text-slate-500 text-xs uppercase tracking-wider">
                {isColumnVisible("photo") && <th className="p-4 font-bold border-b border-slate-200">Photo</th>}
                <SortableHeader label="Article" sortKey="name" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} />
                {isColumnVisible("type") && <SortableHeader label="Type" sortKey="type" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} />}
                {isColumnVisible("category") && <SortableHeader label="Catégorie" sortKey="category" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} />}
                {isColumnVisible("purchase_price") && <SortableHeader label="Prix achat" sortKey="purchasePrice" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("rental_price") && <SortableHeader label="Prix location" sortKey="unitPrice" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("breakage_price") && <SortableHeader label="Prix casse" sortKey="breakagePrice" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("total") && <SortableHeader label="Stock actuel" sortKey="totalStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("available") && <SortableHeader label="Dispo" sortKey="availableStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("reserved") && <SortableHeader label="Réservé" sortKey="reservedStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("out") && <SortableHeader label="Sorti" sortKey="outStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("return") && <SortableHeader label="Retour" sortKey="expectedReturnStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("damaged") && <SortableHeader label="Casse/perte" sortKey="brokenLostStock" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="right" />}
                {isColumnVisible("status") && <SortableHeader label="Statut" sortKey="status" currentSortKey={sortConfig.key} currentDirection={sortConfig.direction} onSort={handleSort} align="center" />}
                <th className="p-4 font-bold border-b border-slate-200 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="text-sm divide-y divide-slate-100">
              {sortedData.map(item => (
                <tr key={item.id} className="hover:bg-slate-50 transition-colors">
                  {isColumnVisible("photo") && <td className="p-4">
                    <div className="w-10 h-10 bg-slate-200 rounded overflow-hidden flex items-center justify-center">
                      {item.imageUrl ? <img src={item.imageUrl} alt={item.name} className="w-full h-full object-cover" /> : <i className="fas fa-image text-slate-400"></i>}
                    </div>
                  </td>}
                  <td className="p-4 font-bold text-slate-800 cursor-pointer" onClick={() => onNavigate("inventory-item", item.id)}>
                    {item.name}
                    <div className="text-xs text-slate-500 font-normal font-mono">
                      {item.code || "Sans code"}
                    </div>
                  </td>
                  {isColumnVisible("type") && <td className="p-4">
                    <span className={`px-2 py-1 text-[10px] font-bold uppercase rounded-full ${
                      item.type === "Location" ? "bg-indigo-100 text-indigo-700" :
                      item.type === "Consommable" ? "bg-amber-100 text-amber-700" :
                      "bg-emerald-100 text-emerald-700"
                    }`}>
                      {item.type}
                    </span>
                  </td>}
                  {isColumnVisible("category") && <td className="p-4 text-slate-600">{item.category}</td>}
                  {isColumnVisible("purchase_price") && <td className="p-4 text-slate-800 text-right">{item.purchasePrice.toLocaleString()} Ar</td>}
                  {isColumnVisible("rental_price") && <td className="p-4 text-slate-800 text-right">{item.unitPrice.toLocaleString()} Ar</td>}
                  {isColumnVisible("breakage_price") && <td className="p-4 text-slate-800 text-right">{item.breakagePrice.toLocaleString()} Ar</td>}
                  {isColumnVisible("total") && <td className="p-4 text-slate-800 font-medium text-right">{item.totalStock}</td>}
                  {isColumnVisible("available") && (
                    <td className="p-4 text-right">
                      <span className="text-emerald-600 font-bold">{item.availableStock}</span>
                      {item.availabilityBlocked && <p className="text-xs text-amber-700">Indisponible sur la période</p>}
                      {item.totalStock > 0 && (
                        <div className="w-16 ml-auto mt-1 h-1.5 bg-slate-100 rounded-full overflow-hidden flex" title={`Disponibilité: ${item.availableStock} / ${item.totalStock} (${Math.round((item.availableStock / item.totalStock) * 100)}%)`}>
                          <div
                            className={`h-full rounded-full transition-all ${
                              item.availableStock === 0
                                ? "bg-rose-500"
                                : item.availableStock / item.totalStock < 0.25
                                  ? "bg-amber-500"
                                  : "bg-emerald-500"
                            }`}
                            style={{ width: `${Math.min(100, Math.max(0, (item.availableStock / item.totalStock) * 100))}%` }}
                          />
                        </div>
                      )}
                    </td>
                  )}
                  {isColumnVisible("reserved") && <td className="p-4 text-blue-600 font-medium text-right" title="Quantité engagée encore présente en stock sur la période ; blocage intégral pour les références non quantifiées">{item.reservedStock}</td>}
                  {isColumnVisible("out") && <td className="p-4 text-purple-600 font-medium text-right">{item.outStock}</td>}
                  {isColumnVisible("return") && <td className="p-4 text-amber-600 font-medium text-right">{item.expectedReturnStock}</td>}
                  {isColumnVisible("damaged") && <td className="p-4 text-red-600 font-medium text-right">{item.brokenLostStock}</td>}
                  {isColumnVisible("status") && <td className="p-4 text-center">
                    {item.status === "OK" ? (
                      <span className="px-2 py-1 bg-emerald-100 text-emerald-700 text-xs font-bold rounded-full">OK</span>
                    ) : item.status === "Bas" ? (
                      <span className="px-2 py-1 bg-amber-100 text-amber-700 text-xs font-bold rounded-full">Bas</span>
                    ) : item.status === "Inactif" ? (
                      <span className="px-2 py-1 bg-slate-100 text-slate-700 text-xs font-bold rounded-full">Inactif</span>
                    ) : (
                      <span className="px-2 py-1 bg-red-100 text-red-700 text-xs font-bold rounded-full">Rupture</span>
                    )}
                  </td>}
                  <td className="p-4 text-right whitespace-nowrap">
                    <button className="text-slate-400 hover:text-tit-600 px-1.5" onClick={() => onNavigate("inventory-item", item.id)} aria-label={`Détail ${item.name}`} title="Détail">
                      <i className="fas fa-eye" aria-hidden="true"></i>
                    </button>
                    <button className="text-slate-400 hover:text-tit-600 px-1.5" onClick={() => handleOpenEdit(item)} aria-label={`Modifier ${item.name}`} title="Modifier">
                      <i className="fas fa-edit" aria-hidden="true"></i>
                    </button>
                    <button className="text-slate-400 hover:text-tit-600 px-1.5" onClick={() => handleOpenAdjustStock(item)} aria-label={`Ajuster stock ${item.name}`} title="Ajuster stock">
                      <i className="fas fa-boxes" aria-hidden="true"></i>
                    </button>
                    <button className="text-slate-400 hover:text-tit-600 px-1.5" onClick={() => handleToggleStatus(item)} aria-label={`${item.isActive ? 'Désactiver' : 'Réactiver'} ${item.name}`} title={item.isActive ? "Désactiver" : "Réactiver"}>
                      <i className={`fas ${item.isActive ? 'fa-ban' : 'fa-check'}`} aria-hidden="true"></i>
                    </button>
                    <button className="text-slate-400 hover:text-rose-600 px-1.5" onClick={() => handleOpenDelete(item)} aria-label={`Supprimer ${item.name}`} title="Supprimer">
                      <i className="fas fa-trash" aria-hidden="true"></i>
                    </button>
                  </td>
                </tr>
              ))}
              {filteredData.length === 0 && (
                <tr>
                  <td colSpan={visibleColumns.length + 2} className="p-8 text-center text-slate-500">Aucun article trouvé.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {isFormOpen && (
        <div className="fixed inset-0 bg-slate-900/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl flex flex-col max-h-[90vh]" role="dialog" aria-modal="true" aria-labelledby="modal-title">
            <div className="p-6 border-b border-slate-200 flex justify-between items-center">
              <h3 id="modal-title" className="text-xl font-bold text-slate-800">
                {formMode === "create" ? "Nouvel Article" : "Modifier l'article"}
              </h3>
              <button onClick={() => setIsFormOpen(false)} className="text-slate-400 hover:text-slate-600">
                <i className="fas fa-times"></i>
              </button>
            </div>
            <form onSubmit={handleSaveForm} className="p-6 overflow-y-auto space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label htmlFor="item-code" className="block text-sm font-medium text-slate-700 mb-1">Code article</label>
                  <input id="item-code" type="text" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.code || ""} onChange={e => setEditForm({...editForm, code: e.target.value})} />
                </div>
                <div>
                  <label htmlFor="item-name" className="block text-sm font-medium text-slate-700 mb-1">Nom de l'article</label>
                  <input id="item-name" type="text" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.name} onChange={e => setEditForm({...editForm, name: e.target.value})} required />
                </div>
                <div>
                  <label htmlFor="item-type" className="block text-sm font-medium text-slate-700 mb-1">Type</label>
                  <select id="item-type" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.type} onChange={e => setEditForm({...editForm, type: e.target.value as "Location" | "Consommable" | "Uniforme"})}>
                    <option value="Location">Location</option>
                    <option value="Consommable">Consommable</option>
                    <option value="Uniforme">Uniforme</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="item-category" className="block text-sm font-medium text-slate-700 mb-1">Catégorie</label>
                  <input id="item-category" type="text" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.category} onChange={e => setEditForm({...editForm, category: e.target.value})} />
                </div>
                <div className="col-span-2">
                  <label htmlFor="item-photo-url" className="block text-sm font-medium text-slate-700 mb-1">Photo de l'article (URL ou Fichier local)</label>
                  <div className="flex gap-4 items-start">
                    <div className="w-24 h-24 bg-slate-100 rounded-lg border border-slate-200 flex items-center justify-center overflow-hidden shrink-0">
                      {editForm.imageUrl ? (
                        <img src={editForm.imageUrl} alt="Prévisualisation" className="w-full h-full object-cover" />
                      ) : (
                        <i className="fas fa-image text-slate-300 text-3xl"></i>
                      )}
                    </div>
                    <div className="flex-1 space-y-3">
                      <div>
                        <input id="item-photo-url" type="text" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.imageUrl || ''} placeholder="https://... (URL externe)" onChange={e => setEditForm({...editForm, imageUrl: e.target.value})} />
                      </div>
                      <div className="flex items-center gap-3">
                        <span className="text-xs text-slate-500 font-bold uppercase">Ou local</span>
                        <div className="flex-1">
                          <input type="file" accept="image/*" className="w-full text-sm text-slate-500 file:mr-4 file:py-2 file:px-4 file:rounded-full file:border-0 file:text-sm file:font-semibold file:bg-tit-50 file:text-tit-700 hover:file:bg-tit-100 cursor-pointer" onChange={(e) => {
                            const file = e.target.files?.[0];
                            if (file) {
                              const url = URL.createObjectURL(file);
                              setEditForm({ ...editForm, imageUrl: url });
                            }
                          }} />
                        </div>
                        {editForm.imageUrl && (
                          <button type="button" onClick={() => setEditForm({ ...editForm, imageUrl: '' })} className="text-xs text-rose-500 hover:text-rose-700 font-bold px-2 py-1">Retirer</button>
                        )}
                      </div>
                      <p className="text-[11px] text-slate-500">L'ERP enregistre les URLs d'images (ex: https://... ou /brand/...). Le fichier local sert d'aperçu temporaire.</p>
                      {editForm.imageUrl && editForm.imageUrl.startsWith("blob:") && (
                        <p className="text-[11px] text-amber-600 font-medium">Aperçu local temporaire actif : saisissez une URL hébergée pour persister l'image après rechargement.</p>
                      )}
                    </div>
                  </div>
                </div>
                <div>
                  <label htmlFor="item-price" className="block text-sm font-medium text-slate-700 mb-1">Prix de location/vente (Ar)</label>
                  <input id="item-price" type="number" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.unitPrice} onChange={e => setEditForm({...editForm, unitPrice: parseInt(e.target.value || '0', 10)})} />
                </div>
                <div>
                  <label htmlFor="item-breakage-price" className="block text-sm font-medium text-slate-700 mb-1">Prix en cas de casse (Ar)</label>
                  <input id="item-breakage-price" type="number" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.breakagePrice} onChange={e => setEditForm({...editForm, breakagePrice: parseInt(e.target.value || '0', 10)})} />
                </div>
                <div>
                  <label htmlFor="low-stock-threshold" className="block text-sm font-medium text-slate-700 mb-1">Seuil de stock faible</label>
                  <input id="low-stock-threshold" type="number" min="0" step="1" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.lowStockThreshold ?? 0} onChange={e => setEditForm({...editForm, lowStockThreshold: e.target.value})} />
                  <p className="text-xs text-slate-500">0 désactive l’alerte de stock faible. La rupture reste signalée.</p>
                </div>
                <div className="col-span-2">
                  <div className="grid grid-cols-2 gap-4 bg-slate-50 p-4 rounded-lg border border-slate-200">
                    <div>
                      <label htmlFor="stock-total" className="block text-sm font-medium text-slate-700 mb-1">Stock Total</label>
                      <input id="stock-total" type="number" min="0" className="w-full border border-slate-300 rounded p-2 text-sm" value={editForm.totalStock} onChange={e => {
                        setEditForm({...editForm, totalStock: parseInt(e.target.value || '0', 10)});
                        setStockError("");
                      }} />
                    </div>
                    <div>
                      <label htmlFor="stock-dispo" className="block text-sm font-medium text-slate-700 mb-1">Stock Disponible (calculé)</label>
                      <input id="stock-dispo" type="number" disabled className="w-full border border-slate-200 bg-slate-100 rounded p-2 text-sm text-slate-500 cursor-not-allowed" value={formMode === "edit" ? validateStockChange(editForm.totalStock, editForm.unavailablePhysicalStock, editForm.availabilityBlocked || !editForm.isActive).newAvailable : editForm.availableStock} />
                    </div>
                    {formMode === "edit" && editForm.totalStock !== originalTotalStock && (
                      <div className="col-span-2 mt-2">
                        <div className="text-sm flex gap-4 mb-3">
                          <div>Valeur actuelle : <span className="font-bold">{originalTotalStock}</span></div>
                          <div>Nouvelle valeur : <span className="font-bold text-indigo-600">{editForm.totalStock}</span></div>
                          <div>Différence : <span className={`font-bold ${editForm.totalStock > originalTotalStock ? 'text-emerald-600' : 'text-rose-600'}`}>{editForm.totalStock > originalTotalStock ? '+' : ''}{editForm.totalStock - originalTotalStock}</span></div>
                        </div>
                        <label htmlFor="stock-change-reason" className="block text-sm font-medium text-slate-700 mb-1">Motif de la modification <span className="text-rose-500">*</span></label>
                        <select id="stock-change-reason" className="w-full border border-slate-300 rounded p-2 text-sm" value={stockChangeReason} onChange={e => {
                          setStockChangeReason(e.target.value);
                          setStockError("");
                        }}>
                          <option value="">Sélectionner un motif...</option>
                          <option value="Inventaire physique">Inventaire physique</option>
                          <option value="Nouvel achat">Nouvel achat</option>
                          <option value="Correction de saisie">Correction de saisie</option>
                          <option value="Mise au rebut">Mise au rebut</option>
                          <option value="Perte validée">Perte validée</option>
                          <option value="Autre">Autre</option>
                        </select>
                      </div>
                    )}
                  </div>
                  {stockError && <div className="mt-2 text-sm text-rose-600 font-medium"><i className="fas fa-exclamation-circle mr-1"></i>{stockError}</div>}
                </div>
              </div>
              <div className="pt-4 flex justify-end gap-3 border-t border-slate-200">
                <button type="button" className="px-4 py-2 border border-slate-300 text-slate-700 rounded font-medium" onClick={() => setIsFormOpen(false)}>Annuler</button>
                <button type="submit" disabled={isSaving || stockConflict} className="px-4 py-2 bg-tit-600 text-white rounded font-bold disabled:opacity-50">{isSaving ? "Enregistrement…" : "Enregistrer"}</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {isAdjustingStock && (
        <div className="fixed inset-0 bg-slate-900/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-xl shadow-xl w-full max-w-sm flex flex-col" role="dialog" aria-modal="true" aria-labelledby="adjust-stock-title">
            <div className="p-6 border-b border-slate-200 flex justify-between items-center">
              <h3 id="adjust-stock-title" className="text-xl font-bold text-slate-800">Ajuster le stock</h3>
              <button onClick={() => { setIsAdjustingStock(false); setStockDelta(0); }} className="text-slate-400 hover:text-slate-600">
                <i className="fas fa-times"></i>
              </button>
            </div>
            <form onSubmit={handleSaveStock} className="p-6 space-y-4">
              <p className="text-sm text-slate-600">Ajoutez ou retirez du stock total (et disponible) pour <strong>{adjustItem?.name}</strong>.</p>
              <div>
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Nouveau Stock Total</label>
                    <input type="number" className="w-full border border-slate-300 rounded p-2 text-sm mb-3" min={0} value={adjustItem ? adjustItem.totalStock + stockDelta : 0} onChange={e => {
                      const val = parseInt(e.target.value || '0', 10);
                      setStockDelta(val - (adjustItem?.totalStock || 0));
                      setStockError("");
                    }} />
                    
                    <label className="block text-sm font-medium text-slate-700 mb-1">Ajustement (ex: +5, -2)</label>
                    <input type="number" className="w-full border border-slate-300 rounded p-2 text-sm" value={stockDelta} onChange={e => {
                      setStockDelta(parseInt(e.target.value || '0', 10));
                      setStockError("");
                    }} />
                  </div>
                  <div>
                    <div className="text-sm bg-slate-50 p-3 rounded border border-slate-200 space-y-2 h-full">
                      <div>Total actuel: <span className="font-bold">{adjustItem?.totalStock}</span></div>
                      <div>Indisponible physiquement : <span className="font-bold">{adjustItem ? adjustItem.unavailablePhysicalStock : 0}</span></div>
                      <div>Nouveau dispo: <span className="font-bold text-emerald-600">{adjustItem ? validateStockChange(adjustItem.totalStock + stockDelta, adjustItem.unavailablePhysicalStock, adjustItem.availabilityBlocked || !adjustItem.isActive).newAvailable : 0}</span></div>
                    </div>
                  </div>
                </div>
              </div>
              <div>
                <label htmlFor="adjust-stock-reason" className="block text-sm font-medium text-slate-700 mb-1">Motif de la modification <span className="text-rose-500">*</span></label>
                <select id="adjust-stock-reason" className="w-full border border-slate-300 rounded p-2 text-sm" value={stockChangeReason} onChange={e => {
                  setStockChangeReason(e.target.value);
                  setStockError("");
                }}>
                  <option value="">Sélectionner un motif...</option>
                  <option value="Inventaire physique">Inventaire physique</option>
                  <option value="Nouvel achat">Nouvel achat</option>
                  <option value="Correction de saisie">Correction de saisie</option>
                  <option value="Mise au rebut">Mise au rebut</option>
                  <option value="Perte validée">Perte validée</option>
                  <option value="Autre">Autre</option>
                </select>
              </div>
              {stockError && <div className="text-sm text-rose-600 font-medium"><i className="fas fa-exclamation-circle mr-1"></i>{stockError}</div>}
              <div className="pt-4 flex justify-end gap-3 border-t border-slate-200">
                <button type="button" className="px-4 py-2 border border-slate-300 text-slate-700 rounded font-medium" onClick={() => { setIsAdjustingStock(false); setStockDelta(0); setStockChangeReason(""); setStockError(""); }}>Annuler</button>
                <button type="submit" disabled={isSaving || stockConflict} className="px-4 py-2 bg-tit-600 text-white rounded font-bold">Appliquer</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {isDeleteOpen && (
        <div className="fixed inset-0 bg-slate-900/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-xl shadow-xl w-full max-w-sm flex flex-col" role="dialog" aria-modal="true" aria-labelledby="delete-title">
            <div className="p-6 border-b border-slate-200">
              <h3 id="delete-title" className="text-xl font-bold text-slate-800">Supprimer l'article ?</h3>
            </div>
            <div className="p-6">
              <p className="text-sm text-slate-600">Cette action supprimera l'article <strong>{deleteItem?.name}</strong> de l'inventaire.</p>
            </div>
            <div className="p-6 pt-0 flex justify-end gap-3">
              <button className="px-4 py-2 border border-slate-300 text-slate-700 rounded font-medium focus:outline-none focus:ring-2 focus:ring-slate-400" onClick={() => setIsDeleteOpen(false)} autoFocus>Annuler</button>
              <button disabled={isSaving} className="px-4 py-2 bg-rose-600 hover:bg-rose-700 text-white rounded font-bold transition-colors disabled:opacity-50" onClick={handleConfirmDelete}>{isSaving ? "Suppression…" : "Supprimer l'article"}</button>
            </div>
          </div>
        </div>
      )}

      {stockRefreshRequired && <div role="alert" className="fixed bottom-20 right-4 z-[60] rounded-lg bg-rose-50 border border-rose-300 p-4"><p>Actualisation du stock nécessaire.</p><button type="button" className="underline" onClick={() => void refreshInventory()}>Actualiser les données</button></div>}
      {toast && (
        <div className="toast fixed bottom-4 right-4 bg-slate-800 text-white px-4 py-2 rounded shadow-lg z-50 flex items-center gap-3">
          <span>{toast}</span>
          <button className="text-slate-400 hover:text-white" onClick={() => setToast(null)}><i className="fas fa-times"></i></button>
        </div>
      )}
    </div>
  );
}
