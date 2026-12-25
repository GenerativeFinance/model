export type CarrierScan = {
  scan_id: string;
  parcel_id: string;
  status: "label_created" | "in_transit" | "out_for_delivery" | "delivered";
  scanned_at: string;
  location: string;
};

type ParcelRow = { status: CarrierScan["status"]; scanned_at: number; location: string };

export function createTrackingProjection() {
  const parcels = new Map<string, ParcelRow>();
  const scans = new Map<string, CarrierScan>();

  function apply(scan: CarrierScan): "stored" | "skipped" {
    if (scans.has(scan.scan_id)) return "skipped";
    const scannedAt = Date.parse(scan.scanned_at);
    if (Number.isNaN(scannedAt)) throw new TypeError(`invalid scan time for ${scan.scan_id}`);
    scans.set(scan.scan_id, scan);

    const current = parcels.get(scan.parcel_id);
    if (current && current.scanned_at >= scannedAt) return "skipped";
    parcels.set(scan.parcel_id, { status: scan.status, scanned_at: scannedAt, location: scan.location });
    return "stored";
  }

  function view(parcelId: string) {
    const row = parcels.get(parcelId);
    if (!row) return null;
    const history = [...scans.values()]
      .filter((scan) => scan.parcel_id === parcelId)
      .sort((a, b) => Date.parse(a.scanned_at) - Date.parse(b.scanned_at))
      .map((scan) => scan.status);
    return { status: row.status, location: row.location, history };
  }

  return { apply, view };
}
