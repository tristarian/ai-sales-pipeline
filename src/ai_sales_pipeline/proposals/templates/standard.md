+++
name = "standard"
title = "Project proposal"

[constants]
validity_days = 30

[slots.deal_title]
kind = "field"
source = "deal.title"
label = "Deal title"

[slots.client_name]
kind = "field"
source = "deal.client"
label = "Client name"

[slots.contact_name]
kind = "field"
source = "deal.contact"
label = "Primary contact"

[slots.scope]
kind = "field"
source = "facts.scope"
label = "Scope"

[slots.deliverables]
kind = "field"
source = "facts.deliverables"
label = "Deliverables"

[slots.validity_days]
kind = "constant"
label = "Validity period in days"

[slots.summary]
kind = "ai"
label = "Summary"
needs = ["facts.scope"]
uses = ["facts.deliverables", "deal.client"]
instruction = "Two or three sentences that say what the project is and what the client receives. Quote the scope wording exactly as it appears in the source."

[slots.timeline]
kind = "ai"
label = "Timeline"
needs = ["facts.dates.kickoff", "facts.dates.deadline"]
instruction = "One or two sentences that state the kickoff date and the deadline, copied exactly as written in the sources. Do not add phases, durations or intermediate dates."

[slots.investment]
kind = "ai"
label = "Investment"
needs = ["deal.value"]
uses = ["facts.budget"]
instruction = "One or two sentences that state the proposed value exactly as written in the source. If a client budget source is given you may mention it, exactly as written. Do not compute, split, round or convert any amount, and do not add payment schedules."

[slots.constraints_response]
kind = "ai"
label = "How we will respect your constraints"
needs = ["facts.constraints"]
instruction = "One sentence for each constraint in the source, starting with the constraint wording exactly as written and then confirming we will work within it. Do not add any commitment that the source does not state."

[slots.stakeholders]
kind = "ai"
label = "Decision-makers"
needs = ["facts.decision_makers"]
instruction = "One or two sentences that name every decision-maker in the source with their title exactly as written, and say they will receive the progress updates."
+++
# Proposal: {{ deal_title }}

Prepared for {{ client_name }}, attention {{ contact_name }}.

## Summary

{{ summary }}

## Scope

{{ scope }}

## Deliverables

{{ deliverables }}

## Timeline

{{ timeline }}

## Investment

{{ investment }}

## Constraints

{{ constraints_response }}

## Decision-makers

{{ stakeholders }}

## Validity

This proposal is valid for {{ validity_days }} days from the date it is sent.
