-- 0005: a question can target one date of a deal (dates.kickoff, dates.deadline) when only the other is known.
alter table tasks drop constraint tasks_missing_field_check;
alter table tasks add constraint tasks_missing_field_check
    check (missing_field is null or missing_field in
           ('scope', 'deliverables', 'budget', 'dates', 'decision_makers', 'constraints',
            'dates.kickoff', 'dates.deadline'));
