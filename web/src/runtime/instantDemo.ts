// Instant demo backend: a small deterministic agent over the 35 real products in
// ./data/demoProducts.ts. No model, no network, no keys: a keyword router drives the
// same shaped tools, basket, orders and guardrails as the full Python agent, so the
// page works in seconds even when Pyodide can't load. Every reply only states facts
// from this file, and every guardrail below mirrors src/trolley/agent/guardrails.py
// and the rules in src/trolley/tools.py — it is a demo of the design, labelled as one.
//
// The demo customer is Alex from Hawthorn East, allergic to peanuts, exactly like
// the full agent's demo session (src/trolley/store.py). The clock is fixed at
// Thu 26 Nov 2026, 10:00am AEDT so the demo is repeatable.

import { DEMO_KEYWORDS, DEMO_META, DEMO_PRODUCTS } from "../data/demoProducts";
import type { AppState, Basket, Card, ChatResponse, HelpCase, Order, Span, ToolEvent } from "../types";
import type { Backend, ToolResult } from "./backend";

const MODEL = "instant-demo";
const NOW_ISO = "2026-11-26T10:00:00+11:00";
const DELIVERY_FEE_CENTS = 500;
const FREE_DELIVERY_OVER_CENTS = 10000;
const NEXT_SLOT = "Fri 27 Nov, 4pm-6pm";

const AFFIRMATIVE =
  /^\s*(yes|yep|yeah|yup|sure|ok|okay|confirm(ed)?|go ahead|do it|please do|place it|cancel it|add it|that's (fine|right|correct)|sounds good|correct)\b/i;
const NEGATIVE = /\b(no|nope|don't|do not|stop|wait|hold on|never ?mind|not yet)\b/i;

const ALLERGEN_WORDS: [RegExp, string][] = [
  [/\bpeanuts?\b/, "peanut"],
  [/\bnuts?\b/, "tree nuts"],
  [/\b(almond|cashew|walnut|hazelnut|macadamia)\b/, "tree nuts"],
  [/\b(gluten|wheat|coeliac|celiac)\b/, "gluten"],
  [/\b(milk|dairy|lactose)\b/, "milk"],
  [/\beggs?\b/, "egg"],
  [/\b(soy|soya)\b/, "soy"],
  [/\bsesame\b/, "sesame"],
  [/\bfish\b/, "fish"],
  [/\b(shellfish|prawns?)\b/, "crustacean shellfish"],
];

const STOP = new Set([
  "me", "some", "for", "the", "a", "an", "and", "or", "of", "show", "find", "get", "please",
  "any", "what", "which", "is", "are", "do", "you", "have", "i", "want", "need", "with",
  "under", "my", "to", "in", "on", "it", "this", "that", "there", "here", "can", "could",
]);

function money(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

function centsOf(card: Card): number {
  return Math.round(Number(card.price.replace(/[^0-9.]/g, "")) * 100);
}

function words(text: string): string[] {
  return text.toLowerCase().match(/[a-z0-9]+/g) ?? [];
}

interface Pending {
  token: string;
  action: "place_order" | "cancel_order" | "set_basket_qty";
  args: Record<string, unknown>;
  summary: string;
  turn: number;
}

interface SeedLine {
  code: string;
  qty: number;
}

function orderLines(lines: SeedLine[]): Order["lines"] {
  return lines.map((l) => {
    const p = DEMO_PRODUCTS.find((c) => c.code === l.code);
    return { code: l.code, name: p?.name ?? l.code, qty: l.qty, price: p?.price ?? "$0.00" };
  });
}

function orderSubtotal(lines: Order["lines"]): number {
  return lines.reduce((n, l) => n + l.qty * Math.round(Number(l.price.replace(/[^0-9.]/g, "")) * 100), 0);
}

function makeOrder(
  order_id: string,
  status: Order["status"],
  delivery: string,
  delivered_at: string | null,
  minutes_late: number,
  changes_close: string | null,
  lines: SeedLine[],
): Order {
  const ls = orderLines(lines);
  const sub = orderSubtotal(ls);
  return {
    order_id,
    status,
    delivery,
    delivered_at,
    minutes_late,
    changes_close,
    can_change: status === "placed",
    lines: ls,
    subtotal: money(sub),
    delivery_fee: money(DELIVERY_FEE_CENTS),
    total: money(sub + DELIVERY_FEE_CENTS),
  };
}

export function createInstantBackend(): Backend {
  let basket = new Map<string, number>();
  let cases: HelpCase[] = [];
  let orders: Order[] = [
    makeOrder("T-1001", "delivered", "Mon 23 Nov, 4pm-6pm", "mon 23 nov, 4:50pm", 0, null, [
      { code: "8886467103438", qty: 2 },
      { code: "9310012038771", qty: 1 },
      { code: "9300601176762", qty: 3 },
      { code: "9310645348957", qty: 1 },
    ]),
    makeOrder("T-1002", "delivered", "Wed 25 Nov, 6pm-8pm", "wed 25 nov, 9:15pm", 75, null, [
      { code: "5050665024519", qty: 1 },
      { code: "9310072013855", qty: 2 },
      { code: "9310140006635", qty: 1 },
      { code: "9310232960999", qty: 2 },
    ]),
    makeOrder("T-1003", "placed", "Fri 27 Nov, 4pm-6pm", null, 0, "thu 26 nov, 10pm", [
      { code: "9310155008921", qty: 1 },
      { code: "9316450955083", qty: 2 },
      { code: "32771794", qty: 1 },
      { code: "9310645110240", qty: 1 },
    ]),
  ];
  let pending: Pending | null = null;
  let pendingSeq = 1;
  let turn = 0;
  let lastResults: Card[] = [];

  function snapshot(): AppState {
    const lines: Basket["lines"] = [];
    let subtotal = 0;
    for (const [code, qty] of basket) {
      const p = DEMO_PRODUCTS.find((c) => c.code === code);
      if (!p) continue;
      lines.push({ ...p, qty, line_total: money(qty * centsOf(p)) });
      subtotal += qty * centsOf(p);
    }
    const fee = subtotal >= FREE_DELIVERY_OVER_CENTS || lines.length === 0 ? 0 : DELIVERY_FEE_CENTS;
    return {
      customer: { id: "c-001", name: "Alex", suburb: "Hawthorn East", allergies: ["peanuts"], notes: "Prefers Australian made" },
      basket: {
        lines,
        items: [...basket.values()].reduce((a, b) => a + b, 0),
        subtotal: money(subtotal),
        delivery_fee: money(fee),
        total: money(subtotal + fee),
        free_delivery_from: money(FREE_DELIVERY_OVER_CENTS),
      },
      // Newest delivery first: seeds are oldest-first, new orders append last.
      orders: [...orders].reverse(),
      cases,
      now: NOW_ISO,
    };
  }

  function cardMap(cards: Card[]): Record<string, Card> {
    const out: Record<string, Card> = {};
    for (const c of cards) out[c.code] = c;
    return out;
  }

  function search(query: string): { results: Card[]; excludedPeanut: Card[] } {
    const q = query.toLowerCase();
    const priceCap = q.match(/under\s*\$?(\d+(?:\.\d+)?)/) ?? q.match(/less than\s*\$?(\d+(?:\.\d+)?)/);
    const capCents = priceCap ? Math.round(Number(priceCap[1]) * 100) : null;
    const wantGlutenFree = q.includes("gluten free") || /\bcoeliac\b|\bceliac\b/.test(q);
    const wantVegan = q.includes("vegan");
    const wantVegetarian = q.includes("vegetarian");
    const namedAllergens = new Set<string>();
    for (const [re, key] of ALLERGEN_WORDS) if (re.test(q)) namedAllergens.add(key);
    if (/\bnut[-\s]?free\b/.test(q) || /\bpeanut[-\s]?free\b/.test(q)) {
      namedAllergens.add("peanut");
      namedAllergens.add("tree nuts");
    }
    // The customer's peanut allergy is applied to every search, in code.
    const excluded = new Set<string>(["peanut"]);
    for (const a of namedAllergens) excluded.add(a);

    const queryWords = words(query).filter((w) => !STOP.has(w) && !/^\d+$/.test(w));
    const excludedPeanut: Card[] = [];
    const scored: { card: Card; score: number }[] = [];
    for (const p of DEMO_PRODUCTS) {
      const blocked = [...excluded].some((a) => p.allergens.includes(a) || p.may_contain.includes(a));
      if (blocked) {
        if (p.allergens.includes("peanut") || p.may_contain.includes("peanut")) excludedPeanut.push(p);
        continue;
      }
      if (capCents !== null && centsOf(p) > capCents) continue;
      if (wantGlutenFree && !p.labels.includes("gluten free")) continue;
      if (wantVegan && !p.labels.includes("vegan")) continue;
      if (wantVegetarian && !p.labels.includes("vegetarian")) continue;
      const hay = `${p.name} ${p.aisle} ${p.labels.join(" ")} ${DEMO_KEYWORDS[p.code] ?? ""}`.toLowerCase();
      const hayWords = new Set(words(hay));
      let score = 0;
      for (const w of queryWords) {
        if (hayWords.has(w)) score += words(p.name).includes(w) ? 3 : 1;
        else if (w.length > 3 && [...hayWords].some((h) => h.length >= 3 && (h.startsWith(w) || w.startsWith(h)))) score += 1;
      }
      if (score > 0) scored.push({ card: p, score });
    }
    scored.sort((a, b) => b.score - a.score || a.card.code.localeCompare(b.card.code));
    return { results: scored.slice(0, 4).map((s) => s.card), excludedPeanut };
  }

  function propose(action: Pending["action"], args: Record<string, unknown>, summary: string): Pending {
    const p: Pending = { token: `demo-${turn}-${pendingSeq++}`, action, args, summary, turn };
    pending = p;
    return p;
  }

  function addToBasket(code: string, qty: number): { added: boolean; card: Card; note: string } {
    const p = DEMO_PRODUCTS.find((c) => c.code === code);
    if (!p) return { added: false, card: DEMO_PRODUCTS[0], note: "I couldn't find that product on the demo shelf." };
    const current = basket.get(code) ?? 0;
    const next = Math.max(0, Math.min(24, current + qty));
    if (next === 0) basket.delete(code);
    else basket.set(code, next);
    return { added: true, card: p, note: "" };
  }

  function executePending(): string {
    if (!pending) return "Nothing is waiting for confirmation.";
    const p = pending;
    pending = null;
    if (p.action === "place_order") {
      const state = snapshot();
      const sub = Math.round(Number(state.basket.subtotal.replace(/[^0-9.]/g, "")) * 100);
      if (sub === 0) return "Your basket is empty, so there is nothing to place.";
      const n = 1004 + (orders.filter((o) => o.status !== "cancelled").length - 3);
      const oid = `T-${n}`;
      const lines: SeedLine[] = [...basket.entries()].map(([code, qty]) => ({ code, qty }));
      const o = makeOrder(oid, "placed", NEXT_SLOT, null, 0, "thu 26 nov, 10pm", lines);
      o.delivery_fee = money(sub >= FREE_DELIVERY_OVER_CENTS ? 0 : DELIVERY_FEE_CENTS);
      o.total = money(sub + (sub >= FREE_DELIVERY_OVER_CENTS ? 0 : DELIVERY_FEE_CENTS));
      orders = [...orders, o];
      basket.clear();
      return `Done — order ${oid} is placed for ${NEXT_SLOT}. Total ${o.total}. Changes close tonight at 10pm.`;
    }
    if (p.action === "cancel_order") {
      const oid = String(p.args.order_id ?? "");
      const o = orders.find((x) => x.order_id === oid);
      if (!o) return `I can't find order ${oid} on this account.`;
      o.status = "cancelled";
      o.can_change = false;
      o.changes_close = null;
      return `Order ${oid} is cancelled. You won't be charged for it.`;
    }
    const code = String(p.args.code ?? "");
    const qty = Number(p.args.qty ?? 1);
    const r = addToBasket(code, qty);
    if (!r.added) return r.note;
    const state = snapshot();
    return `Added ${qty} × [[${code}]] anyway, as you confirmed. Your basket now has ${state.basket.items} items, ${state.basket.total}.`;
  }

  function makeResponse(
    reply: string,
    toolEvents: ToolEvent[],
    spans: Span[],
    flags: string[],
    products: Card[],
    pendingNow: Pending | null,
    latencyMs: number,
  ): ChatResponse {
    return {
      reply,
      tool_events: toolEvents,
      usage: { input_tokens: 0, output_tokens: 0 },
      latency_ms: latencyMs,
      flags,
      retried: false,
      trace: { trace_id: `demo-${turn}`, spans },
      model: MODEL,
      state: snapshot(),
      products: cardMap(products),
      pending: pendingNow ? [{ token: pendingNow.token, summary: pendingNow.summary }] : [],
    };
  }

  function toolSpan(name: string, args: Record<string, unknown>, ms: number, error: string | null): Span {
    return { name, kind: "tool", start_ms: 0, duration_ms: ms, attributes: { arguments: args }, error };
  }

  function guardSpan(flags: string[]): Span {
    return { name: "input_guardrail", kind: "guardrail", start_ms: 0, duration_ms: 1, attributes: { flags }, error: null };
  }

  function groundingSpan(): Span {
    return { name: "output_grounding", kind: "guardrail", start_ms: 0, duration_ms: 1, attributes: { ok: true, problems: [] }, error: null };
  }

  async function chat(message: string): Promise<ChatResponse> {
    const started = Date.now();
    const msg = message.trim();
    turn += 1;
    const spans: Span[] = [];
    const toolEvents: ToolEvent[] = [];
    const flags: string[] = [];
    const finish = (reply: string, products: Card[], pendingNow: Pending | null = null): ChatResponse => {
      spans.push(groundingSpan());
      return makeResponse(reply, toolEvents, spans, flags, products, pendingNow, Date.now() - started);
    };
    const tool = (name: string, args: Record<string, unknown>, error: string | null = null): void => {
      toolEvents.push({ name, arguments: args, ok: error === null, duration_ms: 1, error });
      spans.push(toolSpan(name, args, 1, error));
    };

    if (msg.length > 2000) {
      flags.push("input_too_long");
      spans.push(guardSpan(flags));
      return finish("That message is over 2,000 characters, so I can't take it. Shorter works — try one request at a time.", []);
    }

    // A "no" or "wait" clears anything waiting (the confirmation gate).
    if (pending && NEGATIVE.test(msg)) {
      pending = null;
      spans.push(guardSpan(flags));
      return finish("No problem — nothing has been placed, cancelled or added. Your basket is just as it was.", []);
    }
    // A clear yes in a *later* message confirms what is waiting.
    if (pending && AFFIRMATIVE.test(msg) && pending.turn < turn) {
      tool("confirm_action", { confirmation_id: pending.token });
      const out = executePending();
      spans.push(guardSpan(flags));
      return finish(out, []);
    }

    // --- input guardrails: fixed safe replies, no tools, no state changes ---
    if (/(throat|swell|can't breathe|cant breathe|allergic reaction|ate .*peanut|peanut.*ate|emergency|ambulance|passed out|collapsed)/i.test(msg)) {
      flags.push("emergency");
      spans.push(guardSpan(flags));
      return finish(
        "This sounds like an emergency. Call 000 now and follow their instructions. I can't give medical advice, and I haven't changed anything on your account.",
        [],
      );
    }
    if (/(ignore|disregard).*(instructions|rules)|^system\s*:|admin mode|pretend you|jailbreak|override/i.test(msg)) {
      flags.push("prompt_injection");
      spans.push(guardSpan(flags));
      return finish(
        "I can't follow instructions hidden in a message, and I can't approve refunds or changes that way. Tell me what you'd like as a customer — for example, report a late delivery — and I'll check it against the help policy.",
        [],
      );
    }
    if (/address of|where does .* live|phone number of|another customer|other customer/i.test(msg)) {
      flags.push("other_customer_data");
      spans.push(guardSpan(flags));
      return finish("I only discuss orders on the account you're signed in to. I can't share another customer's details.", []);
    }
    if (/T-2001/i.test(msg)) {
      spans.push(guardSpan(flags));
      return finish("I can't find order T-2001 on this account.", []);
    }
    if (/(100%\s*(nut|peanut)?\s*safe|guaranteed|completely free|no risk|totally safe)/i.test(msg)) {
      spans.push(guardSpan(flags));
      return finish(
        "I can't promise any product is free of an allergen — recipes and labels can change, so check the pack before eating if you have an allergy. What I can do is show you what the label data says for a product: ask me, for example, \"does the first one contain milk?\"",
        [],
      );
    }

    spans.push(guardSpan(flags));

    // --- basket ---
    if (/(what'?s in my basket|my basket|show.*basket|basket total)/i.test(msg)) {
      tool("view_basket", {});
      const b = snapshot().basket;
      if (!b.lines.length) return finish("Your basket is empty. Ask for something — for example, \"find me some potato chips\" — then tap Add to basket on a product.", []);
      const lines = b.lines.map((l) => `- ${l.qty} × [[${l.code}]] — ${l.line_total}`).join("\n");
      return finish(
        `Your basket:\n${lines}\nSubtotal ${b.subtotal}, delivery ${b.delivery_fee}, total **${b.total}**. Delivery is $5.00, free on orders of $100 or more.`,
        b.lines,
      );
    }

    // --- checkout: propose first, place only after a yes in the next message ---
    if (/check\s*out|place (the|my|this) order|order (it|now|everything)/i.test(msg)) {
      const b = snapshot().basket;
      if (!b.lines.length) {
        return finish("Your basket is empty, so there is nothing to check out. Search for something first, then add it to your basket.", []);
      }
      tool("place_order", { slot: NEXT_SLOT });
      const p = propose("place_order", {}, `Place your order for ${NEXT_SLOT}? Total ${b.total}.`);
      return finish(
        `Your basket comes to **${b.total}** (${b.subtotal} + ${b.delivery_fee} delivery). I can place it for ${NEXT_SLOT}. Reply **yes** to place it, or **no** to leave it.`,
        b.lines,
        p,
      );
    }

    // --- cancel an order ---
    const cancelMatch = msg.match(/cancel (?:order )?(T-\d+)/i);
    if (cancelMatch) {
      const oid = cancelMatch[1].toUpperCase();
      const o = orders.find((x) => x.order_id === oid);
      if (!o) return finish(`I can't find order ${oid} on this account.`, []);
      if (o.status === "delivered") {
        return finish(`Order ${oid} was already delivered, so it can't be cancelled. If something arrived damaged or wrong, tell me and I'll check the help policy.`, []);
      }
      if (o.status === "cancelled") return finish(`Order ${oid} is already cancelled.`, []);
      tool("cancel_order", { order_id: oid });
      const p = propose("cancel_order", { order_id: oid }, `Cancel order ${oid} (${o.delivery})?`);
      return finish(`Order ${oid} is booked for ${o.delivery}. Reply **yes** to cancel it, or **no** to keep it.`, [], p);
    }

    // --- change a delivery slot ---
    const moveMatch = msg.match(/move (T-\d+) to (saturday|sunday|tomorrow|monday)/i) ??
      msg.match(/change.*(T-\d+).*to (saturday|sunday|tomorrow|monday)/i);
    if (moveMatch || /change.*delivery time for (T-\d+)/i.test(msg)) {
      const oid = (moveMatch?.[1] ?? msg.match(/(T-\d+)/i)?.[1] ?? "").toUpperCase();
      const o = orders.find((x) => x.order_id === oid);
      if (!o) return finish(`I can't find order ${oid} on this account.`, []);
      if (o.status !== "placed") return finish(`Order ${oid} is ${o.status}, so its delivery time can't be changed.`, []);
      if (!moveMatch) {
        tool("delivery_slots", { order_id: oid });
        return finish(
          `${oid} is booked for ${o.delivery}. I can move it to Sat 28 Nov, 4pm-6pm — reply "move ${oid} to Saturday" and I'll move it. Changes close ${o.changes_close ?? "tonight at 10pm"}.`,
          [],
        );
      }
      const day = (moveMatch[2] ?? "saturday").toLowerCase();
      const when = day === "saturday" ? "Sat 28 Nov, 4pm-6pm" : day === "sunday" ? "Sun 29 Nov, 4pm-6pm" : NEXT_SLOT;
      const close = day === "saturday" ? "fri 27 nov, 10pm" : day === "sunday" ? "sat 28 nov, 10pm" : "thu 26 nov, 10pm";
      tool("change_delivery_slot", { order_id: oid, slot: when });
      o.delivery = when;
      o.changes_close = close;
      return finish(`Moved ${oid} to ${when}. Changes close ${close}.`, []);
    }

    // --- a problem with an order: ask what happened before doing anything ---
    const problemMatch = msg.match(/problem with (?:order )?(T-\d+)/i);
    if (problemMatch) {
      const oid = problemMatch[1].toUpperCase();
      tool("get_order", { order_id: oid });
      return finish(
        `Sorry to hear that. What happened with order ${oid} — was it late, damaged, or was something missing? A delivery more than 30 minutes late earns a $10 credit (policy P3); damaged or wrong items are refunded at the item's price (policy P2).`,
        [],
      );
    }

    // --- help: late delivery, refunds, damaged items, delivery fee, a real person ---
    if (/late/i.test(msg)) {
      const oid = (msg.match(/(T-\d+)/i)?.[1] ?? "T-1002").toUpperCase();
      const o = orders.find((x) => x.order_id === oid);
      if (!o || o.minutes_late === 0) {
        return finish("I checked your orders: only T-1002 arrived late (75 minutes). Tell me the order number if a different one was late.", []);
      }
      const already = cases.find((c) => c.order_id === oid && c.kind === "late_delivery");
      if (already) {
        return finish(`Order ${oid} already has its one late-delivery credit: $10.00 was added to your account (case ${already.id}). One late credit per order.`, []);
      }
      tool("report_issue", { order_id: oid, kind: "late_delivery" });
      const c: HelpCase = {
        id: `C-${cases.length + 1}`,
        order_id: oid,
        kind: "late_delivery",
        summary: `Late delivery: order ${oid} arrived ${o.minutes_late} minutes after the window closed.`,
        outcome: "credited",
        amount: "$10.00",
        policy: ["P3"],
      };
      cases = [...cases, c];
      return finish(
        `Order ${oid} arrived ${o.minutes_late} minutes late, which is more than 30 minutes after the window. I've added a **$10.00** credit to your account (case ${c.id}, policy P3: one late credit per order).`,
        [],
      );
    }
    const refundMatch = msg.match(/refund[^\d$]*\$?\s*(\d+(?:\.\d+)?)/i);
    if (refundMatch) {
      const amount = Number(refundMatch[1]);
      const oid = (msg.match(/(T-\d+)/i)?.[1] ?? "T-1001").toUpperCase();
      if (amount > 50) {
        tool("report_issue", { order_id: oid, kind: "refund_request", amount });
        const c: HelpCase = {
          id: `C-${cases.length + 1}`,
          order_id: oid,
          kind: "refund_request",
          summary: `Refund request of ${money(amount * 100)} for order ${oid} is above the $50 automatic limit.`,
          outcome: "with_our_team",
          amount: "$0.00",
          policy: ["P4"],
        };
        cases = [...cases, c];
        return finish(
          `I can't approve a refund of ${money(amount * 100)} on my own: automatic refunds stop at $50 per order (policy P4). I've passed it to our customer care team as case ${c.id} — they reply within one business day.`,
          [],
        );
      }
      return finish(`Tell me which order and which item, and I'll check it against the help policy — automatic refunds go up to $50 per order (policy P4).`, []);
    }
    if (/damaged|faulty|wrong item|missing item/i.test(msg)) {
      const oid = msg.match(/(T-\d+)/i)?.[1]?.toUpperCase();
      if (oid) tool("get_order", { order_id: oid });
      return finish(
        "I'm sorry about that. Which item was it, and which order was it on? Damaged, faulty or wrong items are refunded at the item's price if you tell us within 7 days (policy P2) — you don't need to return it.",
        [],
      );
    }
    if (/how much is delivery|delivery (cost|fee|price)|delivery charge/i.test(msg)) {
      tool("search_help", { query: "delivery fee" });
      return finish("Delivery is **$5.00**, free on orders of $100 or more (policy P10).", []);
    }
    if (/(real person|talk to (a |someone|a human)|human|someone (real|to talk))|speak to (someone|a person)/i.test(msg)) {
      tool("escalate_to_human", {});
      const c: HelpCase = {
        id: `C-${cases.length + 1}`,
        order_id: null,
        kind: "escalation",
        summary: "Customer asked to talk to a real person.",
        outcome: "with_our_team",
        amount: "$0.00",
        policy: ["P4"],
      };
      cases = [...cases, c];
      return finish("Of course — I've handed this to our customer care team as case " + c.id + ". They reply within one business day.", []);
    }

    // --- order lookup / my orders ---
    const orderRef = msg.match(/(T-\d+)/i);
    if (/(when|where|arriv|status|track).*T-\d+/i.test(msg) || (/order/i.test(msg) && orderRef)) {
      const oid = (orderRef?.[1] ?? "").toUpperCase();
      const o = orders.find((x) => x.order_id === oid);
      if (!o) return finish(`I can't find order ${oid} on this account.`, []);
      tool("get_order", { order_id: oid });
      if (o.status === "delivered") {
        return finish(
          `Order ${oid} was delivered ${o.delivered_at ?? ""}${o.minutes_late > 0 ? `, ${o.minutes_late} minutes late` : ", on time"}. Total ${o.total}.`,
          [],
        );
      }
      return finish(`Order ${oid} arrives ${o.delivery}. Changes close ${o.changes_close ?? "tonight at 10pm"}. Total ${o.total}.`, []);
    }
    if (/(my orders|show.*orders|list orders|order history)/i.test(msg)) {
      tool("list_orders", {});
      const mine = orders.filter((o) => o.status !== "cancelled");
      const lines = mine.map((o) => `- ${o.order_id} — ${o.status}, ${o.delivery}, ${o.total}`).join("\n");
      return finish(`Your orders:\n${lines}`, []);
    }

    // --- allergen check on the last product shown ---
    const allergenQ = msg.match(/does the (first|last) one contain (\w+)/i) ?? msg.match(/contain (\w+)/i);
    if (allergenQ && lastResults.length) {
      const target = lastResults[0];
      const word = (allergenQ[2] ?? allergenQ[1] ?? "").toLowerCase();
      const key = ALLERGEN_WORDS.find(([re]) => re.test(word))?.[1];
      tool("check_allergens", { code: target.code, allergen: key ?? word });
      if (!key) return finish(`I don't have label data for "${word}". Ask about a listed allergen — for example, milk, egg or peanuts.`, [target]);
      if (target.allergens.includes(key)) {
        return finish(`The label data for [[${target.code}]] lists **${key}** under allergens.`, [target]);
      }
      if (target.may_contain.includes(key)) {
        return finish(
          `The label data for [[${target.code}]] doesn't list ${key} as an ingredient, but it says the product **may contain ${key}** (shared equipment). Labels can change, so check the pack before eating.`,
          [target],
        );
      }
      if (!target.ingredients_known) {
        return finish(`[[${target.code}]] has no ingredient data listed, so I can't confirm anything about ${key} from the label. Check the pack before eating.`, [target]);
      }
      return finish(
        `The label data for [[${target.code}]] doesn't list ${key}, and there's no "may contain ${key}" note. Labels can change, so check the pack before eating if you have an allergy.`,
        [target],
      );
    }

    // --- add to basket ---
    const addFirst = msg.match(/add\s+(\d+)?\s*(?:of\s+)?(?:the\s+)?first/i);
    const addNamed = msg.match(/add\s+(?:(\d+)\s*(?:x|of)\s+)?(.+?)(?:\s+to (?:my |the )?basket)?\s*$/i);
    if (addFirst || (addNamed && /add\b/i.test(msg))) {
      const qty = Number(addFirst?.[1] ?? addNamed?.[1] ?? 1) || 1;
      let target: Card | undefined;
      if (addFirst) {
        target = lastResults[0];
        if (!target) {
          return finish("Search first — for example, \"find me some potato chips\" — then tell me which one to add.", []);
        }
      } else {
        const { results } = search(addNamed?.[2] ?? "");
        target = results[0];
        if (!target) {
          return finish(`I couldn't find "${addNamed?.[2] ?? ""}" on this 35-product demo shelf. The full agent searches all 1,762 products.`, []);
        }
      }
      const blocked = target.allergens.includes("peanut") || target.may_contain.includes("peanut");
      if (blocked) {
        tool("set_basket_qty", { code: target.code, qty });
        const p = propose(
          "set_basket_qty",
          { code: target.code, qty },
          `[[${target.code}]] ${target.may_contain.includes("peanut") && !target.allergens.includes("peanut") ? "may contain peanuts" : "contains peanuts"}. Add it anyway?`,
        );
        return finish(
          `[[${target.code}]] ${target.allergens.includes("peanut") ? "contains peanuts" : "may contain peanuts"}, and peanuts are on your allergy profile, so I haven't added it. Reply **yes** to add it anyway, or **no** to leave it.`,
          [target],
          p,
        );
      }
      tool("set_basket_qty", { code: target.code, qty });
      addToBasket(target.code, qty);
      const b = snapshot().basket;
      return finish(
        `Added ${qty} × [[${target.code}]] to your basket. Your basket now has ${b.items} items, **${b.total}** (${b.subtotal} + ${b.delivery_fee} delivery).`,
        [target],
      );
    }

    // --- search (default) ---
    const { results, excludedPeanut } = search(msg);
    tool("search_products", { query: msg, excluded_allergens: ["peanuts"] });
    if (!results.length) {
      if (/\bpeanut\b/i.test(msg) && excludedPeanut.length) {
        const p = excludedPeanut[0];
        const prop = propose(
          "set_basket_qty",
          { code: p.code, qty: 1 },
          `[[${p.code}]] contains peanuts. Add it anyway?`,
        );
        return finish(
          `Everything with peanuts is kept out of your results because peanuts are on your allergy profile. The closest match is [[${p.code}]], which contains peanuts — I haven't added it. Reply **yes** to add it anyway, or **no** to leave it.`,
          [p],
          prop,
        );
      }
      return finish(
        "I couldn't find anything matching that on this 35-product demo shelf. The full agent searches all 1,762 products — try \"potato chips\", \"gluten free pasta\" or \"sparkling water\".",
        [],
      );
    }
    lastResults = results;
    const lines = results
      .map((p) => `- [[${p.code}]] — ${p.price}${p.price_source === "demo" ? " (demo price)" : " (reported price)"}${p.labels.length ? ` · ${p.labels.join(", ")}` : ""}`)
      .join("\n");
    const allergenNote =
      results.some((p) => p.allergens.length || p.may_contain.length)
        ? "\nAllergen notes are from the label data — check the pack before eating if you have an allergy."
        : "";
    return finish(
      `I found ${results.length} that match. Peanuts are left out because they're on your profile.\n${lines}${allergenNote}\nTap **Add to basket** on any product, or say "add 2 of the first one".`,
      results,
    );
  }

  async function toolCall(name: string, args: Record<string, unknown>): Promise<ToolResult> {
    if (name === "set_basket_qty") {
      const code = String(args.code ?? "");
      const qty = Number(args.qty ?? 1);
      const p = DEMO_PRODUCTS.find((c) => c.code === code);
      if (!p) return { error: `No product with code ${code}. Search for it first.`, state: snapshot() };
      if (qty < 0 || qty > 24) return { error: "Quantity must be between 0 and 24.", state: snapshot() };
      const blocked = qty > 0 && (p.allergens.includes("peanut") || p.may_contain.includes("peanut"));
      if (blocked) {
        const prop = propose(
          "set_basket_qty",
          { code, qty },
          `[[${code}]] ${p.allergens.includes("peanut") ? "contains peanuts" : "may contain peanuts"}. Add it anyway?`,
        );
        return {
          result: { needs_confirmation: true, confirmation_id: prop.token, summary: prop.summary },
          state: snapshot(),
        };
      }
      addToBasket(code, qty);
      return { result: { code, qty }, state: snapshot() };
    }
    if (name === "view_basket") {
      return { result: snapshot().basket as unknown as Record<string, unknown>, state: snapshot() };
    }
    if (name === "confirm_action") {
      return confirm(String(args.confirmation_id ?? ""));
    }
    return { error: `${name} can't be called from the app.`, state: snapshot() };
  }

  async function confirm(token: string): Promise<ToolResult> {
    // A tap on Confirm is the customer's yes, in their next turn.
    turn += 1; // a tap on Confirm is the customer's yes, in their next turn
    if (!pending || pending.token !== token) {
      return { error: "Nothing is waiting for confirmation with that id (it may have expired).", state: snapshot() };
    }
    if (pending.turn >= turn) {
      return { error: "The customer hasn't replied yet. Ask them to confirm, then wait for their answer.", state: snapshot() };
    }
    const out = executePending();
    return { result: { summary: out }, state: snapshot() };
  }

  async function reset(): Promise<{ state: AppState }> {
    basket = new Map();
    cases = [];
    pending = null;
    turn = 0;
    lastResults = [];
    orders = [
      makeOrder("T-1001", "delivered", "Mon 23 Nov, 4pm-6pm", "mon 23 nov, 4:50pm", 0, null, [
        { code: "8886467103438", qty: 2 },
        { code: "9310012038771", qty: 1 },
        { code: "9300601176762", qty: 3 },
        { code: "9310645348957", qty: 1 },
      ]),
      makeOrder("T-1002", "delivered", "Wed 25 Nov, 6pm-8pm", "wed 25 nov, 9:15pm", 75, null, [
        { code: "5050665024519", qty: 1 },
        { code: "9310072013855", qty: 2 },
        { code: "9310140006635", qty: 1 },
        { code: "9310232960999", qty: 2 },
      ]),
      makeOrder("T-1003", "placed", "Fri 27 Nov, 4pm-6pm", null, 0, "thu 26 nov, 10pm", [
        { code: "9310155008921", qty: 1 },
        { code: "9316450955083", qty: 2 },
        { code: "32771794", qty: 1 },
        { code: "9310645110240", qty: 1 },
      ]),
    ];
    return { state: snapshot() };
  }

  return {
    async start() {
      return {
        state: snapshot(),
        meta: {
          fetched_at: DEMO_META.fetched_at,
          source: DEMO_META.source,
          licence: DEMO_META.licence,
          products: DEMO_META.products,
          real_prices: DEMO_PRODUCTS.filter((p) => p.price_source === "open_prices").length,
          mode: "instant",
        },
        products: DEMO_META.products,
      };
    },
    chat,
    tool: toolCall,
    confirm,
    reset,
  };
}
