/** Madagascar domestic numbers or explicit international numbers only. */
export function whatsappNumber(phone: string | null | undefined): string | null {
  const raw = (phone ?? "").trim();
  if (!/^\+?[0-9\s().-]+$/.test(raw)) return null;
  let digits = raw.replace(/\D/g, "");
  if (raw.startsWith("+")) {
    // Already international.
  } else if (digits.startsWith("00")) {
    digits = digits.slice(2);
  } else if (/^0[23][0-9]{8}$/.test(digits)) {
    digits = "261" + digits.slice(1);
  } else if (!/^261[23][0-9]{8}$/.test(digits)) {
    return null;
  }
  if (!/^[1-9][0-9]{7,14}$/.test(digits)) return null;
  if (digits.startsWith("261") && !/^261[23][0-9]{8}$/.test(digits)) return null;
  return digits;
}

export function whatsappLink(phone: string | null | undefined, message: string): string | null {
  const number = whatsappNumber(phone);
  return number ? `https://wa.me/${number}?text=${encodeURIComponent(message)}` : null;
}
