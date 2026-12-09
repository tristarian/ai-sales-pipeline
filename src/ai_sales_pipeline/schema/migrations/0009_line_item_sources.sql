-- 0009: where a proposal line item came from.
--
-- Proposal generation (P3) writes the line items an invoice is later drafted from. Each line records the source
-- fields it was built from, and a line whose price no source states carries a flag (unit price 0, never invented)
-- until a person sets the price. Line items still change only while the proposal is a draft (0008).

alter table proposal_line_items
    add column flag       text,
    add column source_ids jsonb not null default '[]'::jsonb;
