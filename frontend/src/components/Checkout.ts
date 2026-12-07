/** Razorpay Standard Checkout: loads Razorpay's script once and opens its payment window. */

type RazorpayResponse = { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string };
type RazorpayInstance = { open: () => void; on: (ev: string, fn: (r: { error?: { description?: string } }) => void) => void };
declare global {
  interface Window {
    Razorpay?: new (options: Record<string, unknown>) => RazorpayInstance;
  }
}

let loading: Promise<void> | null = null;

function loadScript(): Promise<void> {
  if (window.Razorpay) return Promise.resolve();
  loading ??= new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => {
      loading = null;
      reject(new Error("Couldn't load Razorpay. Check your connection and try again."));
    };
    document.head.appendChild(s);
  });
  return loading;
}

/** Opens checkout. Resolves with Razorpay's response after a successful payment, null if the
 *  window was closed; rejects if the payment failed. The caller must still verify it with
 *  the server: the browser's word alone never unlocks premium. */
export async function payWithRazorpay(order: {
  key_id: string; order_id: string; amount: number; currency: string; name: string; email: string; description: string;
}): Promise<RazorpayResponse | null> {
  await loadScript();
  return new Promise((resolve, reject) => {
    const rzp = new window.Razorpay!({
      key: order.key_id,
      order_id: order.order_id,
      amount: order.amount,
      currency: order.currency,
      name: "Cinephile",
      description: order.description,
      prefill: { name: order.name, email: order.email },
      // The page stays visible, dimmed, behind the payment window (see .razorpay-backdrop in styles.css).
      theme: { color: "#000000", backdrop_color: "rgba(0, 0, 0, 0.55)" },
      handler: (r: RazorpayResponse) => resolve(r),
      modal: { ondismiss: () => resolve(null) },
    });
    rzp.on("payment.failed", (r) => reject(new Error(r.error?.description || "The payment didn't go through.")));
    rzp.open();
  });
}
