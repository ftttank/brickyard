---
order: 300
brief: the fields a result is handed in as, and what goes in each
stale_if: `ab done` / `ab wait` stop taking the result as one JSON file of fields (--fields-file, result_schema.json), or done results stop mixing records (sources, commits, file and function names) into the text the user reads even without the refusal (R6802)
part: section
trigger: start
---
{if field brief|brief-plan}## Handing in the result
Write it as one JSON object to a file in `_scratch` with your file-writing tool (no shell quoting), then `{ab} done <id> --fields-file <path>` (`wait` too). Keys, in this order; a refusal names the JSON path to fix (`basis[1].from`):
{end}{result-fields}{if field brief|brief-plan|explain}
A decision later rounds must follow goes into the checklist item it binds (its `what` or `done`) or the `conclusion`, never only in `explain`: later cards see `explain` only of the round they Quote.
A card of another family is written `<family>:<id>` (`other-family:R6986`) in any field: a bare id is a card of this board, and the console and `ab show` look it up there.{end}
