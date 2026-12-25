import { AccessError, createApp } from "../../_lib/app.ts";

export type Seat = { seatId: string; organizationId: string; email: string; owner: boolean };

export function seatsApi(seats: Seat[]) {
  const app = createApp({ seats });

  app.get("/seats", (c) => {
    const me = c.get("principal");
    return c.json(seats.filter((s) => s.organizationId === me.organizationId));
  });

  app.delete("/seats/:seatId", (c) => {
    const me = c.get("principal");
    if (me.role !== "admin") throw new AccessError(403, "not_allowed");
    const index = seats.findIndex(
      (s) => s.seatId === c.req.param("seatId") && s.organizationId === me.organizationId,
    );
    if (index < 0) throw new AccessError(404, "seat_not_found");
    if (seats[index].owner) throw new AccessError(409, "owner_seat");
    const [removed] = seats.splice(index, 1);
    return c.json({ removed: removed.seatId });
  });

  return app;
}
