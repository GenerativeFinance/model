import { closeStorefront } from './storefront-actions.ts';

type Props = {
  storefront: { id: string; name: string; state: 'open' | 'closed' };
  viewer: { displayName: string; position: 'owner' | 'staff' };
};

export function DangerZone({ storefront, viewer }: Props) {
  if (storefront.state === 'closed') {
    return <p className="muted">{storefront.name} is closed. Buyers can still see past orders.</p>;
  }

  return (
    <section aria-labelledby="danger-title">
      <h2 id="danger-title">Close storefront</h2>
      <p>Listings are taken offline and open carts are emptied.</p>
      {viewer.position === 'owner' ? (
        <form action={closeStorefront}>
          <input type="hidden" name="reason" value="requested_in_settings" />
          <button type="submit" className="destructive">
            Close {storefront.name}
          </button>
        </form>
      ) : (
        <p>Only the owner can close this storefront, {viewer.displayName}.</p>
      )}
    </section>
  );
}
