/* Metadata only, because the page is a Client Component and `metadata` is
   resolved on the server. noindex because the path contains a payment
   reference: it is not secret, but a search engine holding a list of them
   serves nobody. */
export const metadata = {
  title: "Pay by UPI | WhichCloud",
  description: "Complete your WhichCloud plan payment by UPI transfer.",
  robots: { index: false, follow: false },
};

export default function UpiCheckoutLayout({
  children,
}: LayoutProps<"/checkout/upi/[reference]">) {
  return children;
}
