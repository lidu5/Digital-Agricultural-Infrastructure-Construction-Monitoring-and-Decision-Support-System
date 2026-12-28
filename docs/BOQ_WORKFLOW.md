# BOQ Workflow — Engineer's Guide

How to get a contract's Bill of Quantities into the system and keep its physical and financial progress correct. Everything below happens on the **contract page**, mostly in the **"BOQ & Physical Progress"** and **"IPCs"** tabs.

## 1. Fill the template

On the contract page, open the **"BOQ & Physical Progress"** tab. In the **"Import BOQ from Excel"** card, click **Download template** to get `SSIP_BOQ_Template.xlsx`.

The workbook has four sheets: `BOQ Summary`, `Detail BoQ`, `Units`, `Checks`. You only fill in `Detail BoQ`:

- **Numbering** — write `Bill No. 1`, `Bill No. 2`, … for each bill; section rows numbered `1.1`, `1.2`, … ; item rows numbered `1.1.1`, `1.1.2`, …
- **Columns** — `No.`, `Description`, `Unit`, `Quantity`, `Unit Rate (ETB)`, `Total Price (ETB)`. Leave `No.` blank on notes/spacer rows.
- **Units** — only the units listed on the `Units` sheet are accepted (`m`, `m2`, `m3`, `km`, `kg`, `ton`, `No.`, `Set`, `LS`, `PS`, `Day`, `Month`, `%`).
- **Totals** — let Excel calculate `Total Price` and the `BOQ Summary` figures. If you type totals by hand and they don't match the line items, the import is refused; open the file, let it recalculate, save, and upload again.

## 2. Import it

Back in the **"Import BOQ from Excel"** card:

1. Choose the filled workbook under **Filled SSIP BOQ workbook** (`.xlsx` only, max 5 MB).
2. Click **Preview import**. You get a report: number of bills, sections, items, the BOQ total, and a comparison box:
   - **Green** — BOQ total matches the contract amount (excl. VAT). Safe to proceed.
   - **Blue** — it matches the contract amount *including* VAT.
   - **Amber** — it doesn't match; the difference is shown. You can still confirm, but double-check the file first.
   - A red **Errors** table lists every problem as `Sheet / Row / Message`; amber **Warnings** are worth reading but don't block.
3. Click **Confirm import**. The BOQ is written and locked to the contract.

If the contract already has a BOQ, you must tick **"Replace the existing BOQ — I understand this cannot be undone"** before **Confirm import (replace)** works. Once any physical progress is recorded, replacing is blocked entirely — changes after that go through a Variation Order.

## 3. Record physical progress

In the same tab, click **Record Progress**. The **"Record physical progress"** screen opens:

- Pick one **Record date** for the whole grid. A future date shows a warning but still saves.
- Type the **cumulative** quantity completed into **New Cumulative Qty** — the running total so far, not just this period's work. Blank rows are skipped. The **Latest Qty** column shows the last recorded figure.
- Over-quantity is allowed: if a line exceeds its BOQ quantity it gets an **over** flag, and that line's contribution is capped at 100%.
- The footer counts the lines to be saved. Click **Save progress**. Lines are saved independently — if some fail you'll see *"N saved, M failed"* and only the failed rows keep their entries so you can fix and retry.
- Saving the same item twice on the same date is refused with *"A reading for this item on `<date>` already exists"* — find that row in the **Physical Progress History** table (below the BOQ grid) and use the pencil to edit it, or the trash icon to delete it.

## 4. Fill the IPC breakdown

When you save an IPC on the **"IPCs"** tab, the prompt **"Fill BOQ breakdown now?"** appears (skipped if the IPC is already reconciled). **Yes** opens the **"IPC BOQ breakdown"** screen; **Later** skips it — you can always reopen it with the chart icon on the IPC's row.

On the breakdown screen, type the quantity certified *in this IPC* into each line's **This Period** column. The footer shows **Lines total** next to the IPC's **Certified** amount:

- **"Matches" (green)** — your line quantities add up to the certified amount. Save it; the IPC's badge turns **matched**.
- **Difference shown (amber)** — the breakdown doesn't equal the certified amount. Check the entries; you can still save, but the IPC badge becomes **mismatch**.
- **Over the cap** — a line whose cumulative quantity would exceed the BOQ quantity is refused: *"Quantities over the BOQ cap — nothing was saved"*, listing what was asked vs. what's left. Nothing is written until you fix it.
- **Badge meanings** — `pending` = no breakdown filled yet; `mismatch` = filled but doesn't equal certified; `matched` = reconciled. If the certified amount is edited after matching, the IPC drops back to `mismatch` and its lines are flagged *unreconciled* — reopen the breakdown and re-save.
- Editing a **paid** IPC's breakdown asks for a reason, which is recorded in the audit log.

## 5. Reminders

Two places flag unfinished reconciliation:

- **Contract page, "IPCs" tab** — an amber **"IPC BOQ reminders"** card shows `N breakdown pending · N mismatch` and lists each IPC with an **Open breakdown** button.
- **National dashboard** — the same **"IPC BOQ reminders"** card sits under the top tiles; each link jumps straight to that IPC's breakdown. Regional managers see only their region's IPCs.

One caveat on progress percentages: the **Financial** figure (contract page and dashboard chart) is `Σ IPC certified ÷ contract amount` — **variations are not included**; their approved totals are shown separately.
