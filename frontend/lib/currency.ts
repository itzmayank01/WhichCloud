/**
 * Multi-Currency conversion and formatting utility.
 * Allows WhichCloud users to view cloud bills and estimates in their preferred currency.
 */

export type CurrencyCode = "USD" | "EUR" | "GBP" | "INR" | "JPY";

export interface CurrencyConfig {
  code: CurrencyCode;
  symbol: string;
  rate: number; // Against USD
  label: string;
}

/**
 * When these rates were last set by hand.
 *
 * They are FIXED, not fetched. Cloud bills are denominated in USD, so every
 * non-USD figure on the FinOps pages is a conversion at the rate below --
 * and the page rendered those to the cent, with no indication that the rate
 * was a constant someone typed months ago. A bill shown as "₹87,564.95"
 * reads as an amount, not an approximation, and it drifts further from the
 * truth every week nobody edits this file.
 *
 * Fixing the rate is a reasonable choice (a live FX feed is another
 * dependency and another thing to fail). Presenting it as exact is not --
 * hence `conversionNote` below, which the UI shows whenever a non-USD
 * currency is selected.
 */
export const RATES_AS_OF = "December 2026";

export const CURRENCIES: Record<CurrencyCode, CurrencyConfig> = {
  USD: { code: "USD", symbol: "$", rate: 1.0, label: "USD ($) - US Dollar" },
  EUR: { code: "EUR", symbol: "€", rate: 0.92, label: "EUR (€) - Euro" },
  GBP: { code: "GBP", symbol: "£", rate: 0.79, label: "GBP (£) - British Pound" },
  INR: { code: "INR", symbol: "₹", rate: 86.5, label: "INR (₹) - Indian Rupee" },
  JPY: { code: "JPY", symbol: "¥", rate: 154.0, label: "JPY (¥) - Japanese Yen" },
};

/**
 * One sentence naming the rate behind every converted figure on screen, or
 * null when nothing is being converted (USD, or an unknown code that falls
 * back to USD). Shown once near the currency switcher rather than as a
 * marker on each of the ~60 formatted values, which would be noise.
 */
export function conversionNote(currency: CurrencyCode): string | null {
  const config = CURRENCIES[currency];
  if (!config || config.code === "USD") return null;
  return (
    `Converted from USD at ${config.symbol}${config.rate} per $1 — an ` +
    `indicative rate set in ${RATES_AS_OF}, not a live one. Your provider ` +
    `bills in USD.`
  );
}

/**
 * Format a USD cost value into the selected currency.
 */
export function formatCurrency(
  valueUsd: number,
  currency: CurrencyCode = "USD",
  decimals: number = 2
): string {
  const config = CURRENCIES[currency] || CURRENCIES.USD;
  const converted = valueUsd * config.rate;

  if (currency === "JPY") {
    // JPY does not typically use decimal places
    return `${config.symbol}${Math.round(converted).toLocaleString("en-US")}`;
  }

  return `${config.symbol}${converted.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}
