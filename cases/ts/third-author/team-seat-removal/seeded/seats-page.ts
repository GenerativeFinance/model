import type { Principal } from "../../_lib/app.ts";
import type { Seat } from "./seats-api.ts";

const escapeHtml = (text: string) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");

function seatRow(seat: Seat, canManage: boolean) {
  const cells = [`<td>${escapeHtml(seat.email)}</td>`];
  if (canManage && !seat.owner) {
    cells.push(`<td><button data-remove="${escapeHtml(seat.seatId)}">Remove</button></td>`);
  } else {
    cells.push("<td></td>");
  }
  return `<tr>${cells.join("")}</tr>`;
}

export function renderSeatsPage(viewer: Principal, seats: Seat[]) {
  const canManage = viewer.role === "admin";
  const heading = canManage ? "Manage seats" : "Your team";
  const rows = seats.map((seat) => seatRow(seat, canManage)).join("");
  return `<h1>${heading}</h1><table>${rows}</table>`;
}
