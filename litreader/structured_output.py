"""Strict CLI transport for plans, preserving the original application's schema."""
from copy import deepcopy
from .coverage_policy import coverage_evidence_policy, SCREEN_TRANSPORT_VERSION


def plan_wire_schema(schema):
    """Constrain the plan tree; represent open-ended dictionaries as entries.

    The review schema allows arbitrary condition and citation keys. They cannot
    be strict object properties, but putting the *entire* plan in one JSON
    string loses all structural constraints and permits empty/malformed plans.
    """
    def convert(node):
        if not isinstance(node, dict):
            return node
        if node.get("type") == "object" and not node.get("properties"):
            value_schema = node.get("additionalProperties")
            if isinstance(value_schema, dict) and value_schema:
                return {"type": "object", "properties": {"entries": {"type": "array", "items": {
                    "type": "object", "properties": {"key": {"type": "string"}, "value": convert(value_schema)},
                    "required": ["key", "value"], "additionalProperties": False}}},
                    "required": ["entries"], "additionalProperties": False}
            return {"$ref": "#/$defs/ReaderDictionary"}
        result = {key: deepcopy(value) for key, value in node.items() if key not in {"default", "title"}}
        for key in ("$defs", "properties"):
            if key in result:
                result[key] = {name: convert(value) for name, value in result[key].items()}
        if "items" in result:
            result["items"] = convert(result["items"])
        for key in ("anyOf", "oneOf", "allOf"):
            if key in result:
                result[key] = [convert(value) for value in result[key]]
        if result.get("type") == "object":
            result["additionalProperties"] = False
            result["required"] = list(result.get("properties", {}))
        return result
    result = convert(schema)
    definitions = result.setdefault("$defs", {})
    definitions["ReaderDictionary"] = {
        "type": "object", "properties": {"entries": {"type": "array", "items": {
            "type": "object", "properties": {"key": {"type": "string"}, "value": {"$ref": "#/$defs/ReaderValue"}},
            "required": ["key", "value"], "additionalProperties": False}}},
        "required": ["entries"], "additionalProperties": False}
    definitions["ReaderValue"] = {"anyOf": [
        {"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
        {"type": "array", "items": {"$ref": "#/$defs/ReaderValue"}}, {"$ref": "#/$defs/ReaderDictionary"}]}
    return result


def decode_plan(value, schema):
    """Decode dictionaries only, without repairing or inventing any content."""
    def decode_value(item, path):
        if isinstance(item, dict):
            if set(item) != {"entries"} or not isinstance(item["entries"], list):
                raise ValueError(f"{path}: expected a dictionary entries object")
            result = {}
            for entry in item["entries"]:
                if not isinstance(entry, dict) or set(entry) != {"key", "value"} or not isinstance(entry["key"], str):
                    raise ValueError(f"{path}: invalid dictionary entry")
                if entry["key"] in result:
                    raise ValueError(f"{path}: duplicate dictionary key {entry['key']}")
                result[entry["key"]] = decode_value(entry["value"], f"{path}.{entry['key']}")
            return result
        if isinstance(item, list):
            return [decode_value(val, f"{path}[{i}]") for i, val in enumerate(item)]
        return item

    def decode(item, node, path):
        if "$ref" in node:
            node = schema["$defs"][node["$ref"].rsplit("/", 1)[-1]]
        if node.get("type") == "object" and not node.get("properties"):
            if not isinstance(item, dict):
                raise ValueError(f"{path}: expected a dictionary entries object")
            return decode_value(item, path)
        if node.get("type") == "object" and isinstance(item, dict):
            return {key: decode(val, node["properties"][key], f"{path}.{key}")
                    if key in node["properties"] else val for key, val in item.items()}
        if node.get("type") == "array" and isinstance(item, list):
            return [decode(val, node["items"], f"{path}[{i}]") for i, val in enumerate(item)]
        return item
    return decode(value, schema, "plan")


def screen_wire_schema(schema, inputs, stage):
    """Bind identity and evidence choices in the grammar, not in free-text IDs."""
    result = plan_wire_schema(schema)
    if stage != "section_coverage":
        identity = "reading_id" if stage == "section_screen" else "paper_id"
        definition = "PaperDecision" if stage == "section_screen" else "Decision" if stage == "expansion_screen" else "CandidateDecision"
        properties = {}
        for candidate in inputs["candidates"]:
            key = candidate[identity]
            item = deepcopy(result["$defs"][definition])
            item["properties"].pop(identity)
            item["required"].remove(identity)
            if stage == "section_screen":
                eids = [e["id"] for e in inputs["evidence"] if e["reading_id"] == key]
                field = item["properties"]["evidence_ids"]
                if eids:
                    field["items"]["enum"] = eids
                else:
                    field["items"].pop("enum", None)
                    field["maxItems"] = 0
                    item["properties"]["classification"]["enum"] = ["needs_review", "excluded"]
            elif stage in {"candidate_screen", "expansion_screen"}:
                fields = [name for name in ("title","abstract") if isinstance(candidate.get(name),str) and candidate[name].strip()]
                quotes = item["properties"]["metadata_quotes"]
                quotes["items"] = {"type":"string", "enum":fields} if fields else {"type":"string"}
                if not fields:
                    quotes["maxItems"] = 0
                if "abstract" not in fields and not (stage == "expansion_screen" and candidate.get("catalog_only") is True and "title" in fields):
                    item["properties"]["classification"]["enum"] = (["uncertain", "irrelevant"] if stage == "expansion_screen"
                                                                       else ["needs_review", "excluded"])
            if stage in {'section_screen','candidate_screen'}:
                classes = item['properties']['classification'].get('enum', [])
                usable = [c for c in classes if c in {'direct','background'}]
                if usable:
                    selected = deepcopy(item)
                    selected['properties']['classification']['enum'] = usable
                    selected['properties']['need_ids']['minItems'] = 1
                    field = 'evidence_ids' if stage=='section_screen' else 'metadata_quotes'
                    selected['properties'][field]['minItems'] = 1
                    uncertain = deepcopy(item)
                    uncertain['properties']['classification']['enum'] = [c for c in classes if c not in usable]
                    item = {'anyOf': [selected, uncertain]}
            properties[key] = item
        result["properties"]["decisions"] = {"type": "object", "properties": properties,
                                                 "required": list(properties), "additionalProperties": False}
    if stage == "section_coverage":
        properties = {}
        for need in inputs["requirement"]["needs"]:
            item = deepcopy(result["$defs"]["NeedCoverage"])
            item["properties"].pop("need_id")
            item["required"].remove("need_id")
            if stage == "section_coverage":
                # A cross-paper union can have hundreds of opaque hash strings.
                # Keep its transport grammar simple; the original schema and
                # section validator still reject every unknown/unassigned ID.
                item["properties"]["evidence_ids"]["items"].pop("enum", None)
                if "decisions" in inputs:
                    policy = coverage_evidence_policy(need, inputs['decisions'])
                    allowed = policy['contextual']
                    if allowed:
                        item["properties"]["evidence_ids"]["items"]["enum"] = sorted(allowed)
                    else:
                        item["properties"]["evidence_ids"]["maxItems"] = 0
                    # Background can explain a gap, but cannot establish a
                    # performance/mechanism result. Encode the same distinction
                    # as validate_screen before generation, not only afterwards.
                    contextual = deepcopy(item)
                    contextual['properties']['status']['enum'] = ['partial', 'missing']
                    accepted = policy['supported']
                    if accepted:
                        supported = deepcopy(item)
                        supported['properties']['status']['enum'] = ['supported']
                        supported['properties']['evidence_ids']['items']['enum'] = sorted(accepted)
                        supported['properties']['evidence_ids']['minItems'] = 1
                        item = {'anyOf': [supported, contextual]}
                    else:
                        item = contextual
            properties[need["id"]] = item
        result["properties"]["coverage"] = {"type": "object", "properties": properties,
                                                "required": list(properties), "additionalProperties": False}
    return result


def decode_screen(value, inputs, stage):
    result = {}
    if stage != "section_coverage":
        identity = "reading_id" if stage == "section_screen" else "paper_id"
        expected = [c[identity] for c in inputs["candidates"]]
        if not isinstance(value.get("decisions"), dict) or set(value["decisions"]) != set(expected):
            raise ValueError("SCREEN_TRANSPORT_ID_MISMATCH")
        result = {"decisions": [{identity: key, **value["decisions"][key]} for key in expected]}
    if stage == "section_coverage":
        ids = [n["id"] for n in inputs["requirement"]["needs"]]
        if not isinstance(value.get("coverage"), dict) or set(value["coverage"]) != set(ids):
            raise ValueError("SCREEN_TRANSPORT_NEED_MISMATCH")
        result["coverage"] = [{"need_id": key, **value["coverage"][key]} for key in ids]
    return result


def coverage_references(inputs, schema):
    """Use short numeric wire references; never change stored evidence identity."""
    projected = deepcopy(inputs)
    mapping = {index: row["id"] for index, row in enumerate(inputs["evidence"], 1)}
    reverse = {value:key for key,value in mapping.items()}
    for row in projected["evidence"]:
        original = row["id"]
        row.update(id=reverse[original], original_evidence_id=original)
    for decision in projected["decisions"]:
        decision["evidence_ids"] = [reverse[eid] for eid in decision["evidence_ids"]]
    projected['coverage_evidence_policy'] = {need['id']: coverage_evidence_policy(need, projected['decisions'])
                                              for need in inputs.get('requirement', {}).get('needs', [])}
    projected_schema = deepcopy(schema)
    field = projected_schema["$defs"]["NeedCoverage"]["properties"]["evidence_ids"]
    field["items"] = {"type":"integer", "minimum":1, "maximum":max(1,len(mapping))}
    if not mapping:
        field["maxItems"] = 0
    return projected, projected_schema, mapping


def screen_repair_context(bundle):
    """Keep rejected outputs in provenance, not in a fresh scientific judgment."""
    if bundle.get('stage') not in {'section_screen','candidate_screen','section_coverage'} or not bundle.get('validation_feedback'):
        return bundle
    projected = deepcopy(bundle)
    previous = projected['validation_feedback']
    projected['validation_feedback'] = {
        'error': str(previous.get('error', '')).split(':', 1)[0],
        'instruction': 'Re-evaluate the complete stage from the frozen evidence and decisions. Follow the per-paper and per-need output constraints. Do not infer relevance or support from a previous rejected output. Preserve uncertainty; never promote background evidence into direct performance or mechanism support.'}
    return projected


def restore_coverage_references(result, mapping):
    restored = deepcopy(result)
    for item in restored["coverage"]:
        if any(type(ref) is not int or ref not in mapping for ref in item["evidence_ids"]):
            raise ValueError("UNKNOWN_COVERAGE_REFERENCE")
        item["evidence_ids"] = [mapping[ref] for ref in item["evidence_ids"]]
    return restored


def restore_metadata_quotes(result, inputs):
    restored = deepcopy(result)
    papers = {p["paper_id"]:p for p in inputs["candidates"]}
    for decision in restored["decisions"]:
        paper = papers[decision["paper_id"]]
        fields = decision["metadata_quotes"]
        if any(key not in {"title","abstract"} or not isinstance(paper.get(key),str) or not paper[key].strip() for key in fields):
            raise ValueError("UNKNOWN_METADATA_REFERENCE")
        decision["metadata_quotes"] = [paper[key] for key in fields]
    return restored
