---
order: 300
brief: the fields a result is handed in as, and what goes in each
stale_if: `ab done` / `ab wait` stop taking the result as one JSON file of fields (--fields-file, result_schema.json), or done results stop mixing records (sources, commits, file and function names) into the text the user reads even without the refusal (R6802)
watch: [brickyard:src/brickyard/result_schema.json, brickyard:prompts/brickyard/result_schema.prompts.md, brickyard:src/brickyard/result_schema.py#brief_lines, brickyard:src/brickyard/result_schema.py#validate]
class: interface
part: section
trigger: start
---
{if field brief|brief-plan}## Handing in the result
Write it as one JSON object to a file in `_scratch` with your file-writing tool (no shell quoting), then `{ab} done <id> --fields-file <path>` (`wait` too). Keys, in this order:
{end}{result-fields}{if field brief|brief-plan|explain}
A decision later rounds must follow goes into the checklist item it binds or the `conclusion`, never only in `explain`: later cards see `explain` only of the round they Quote.
A card of another family is written `<family>:<id>` (`other-family:R6986`) in any field: a bare id is a card of this board, and the console and `ab show` look it up there.{end}
