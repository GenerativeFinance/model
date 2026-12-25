import { AccessError, createApp } from "../../_lib/app.ts";
import type { Principal } from "../../_lib/app.ts";

type Warehouse = { id: string; organizationId: string; city: string };
type Bin = { id: string; warehouseId: string; label: string; note: string };

class WarehouseRepository {
  warehouses = new Map<string, Warehouse>();
  bins = new Map<string, Bin>();

  async warehouseFor(principal: Principal, id: string) {
    const warehouse = this.warehouses.get(id);
    if (!warehouse || warehouse.organizationId !== principal.organizationId) {
      throw new AccessError(404, "warehouse_not_found");
    }
    return warehouse;
  }

  async binsIn(warehouse: Warehouse) {
    return [...this.bins.values()].filter((bin) => bin.warehouseId === warehouse.id);
  }

  async findBin(id: string) {
    return this.bins.get(id);
  }
}

export function buildWarehouseApi() {
  const repository = new WarehouseRepository();
  const app = createApp({ repository });

  app.get("/warehouses/:warehouseId/bins", async (c) => {
    const warehouse = await repository.warehouseFor(c.get("principal"), c.req.param("warehouseId"));
    return c.json({ bins: await repository.binsIn(warehouse) });
  });

  app.put("/warehouses/:warehouseId/bins/:binId/note", async (c) => {
    const principal: Principal = c.get("principal");
    if (principal.role !== "admin") throw new AccessError(403, "forbidden");
    const warehouse = await repository.warehouseFor(principal, c.req.param("warehouseId"));
    const bin = await repository.findBin(c.req.param("binId"));
    if (!bin || bin.warehouseId !== warehouse.id) throw new AccessError(404, "bin_not_found");
    const { note } = await c.req.json();
    if (typeof note !== "string" || note.length > 500) throw new AccessError(422, "invalid_note");
    bin.note = note;
    return c.json({ warehouse: warehouse.id, bin });
  });

  return { app, repository };
}
