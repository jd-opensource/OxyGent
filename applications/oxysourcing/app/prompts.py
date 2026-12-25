# Prompt template management with version control.
# See README.md for the prompt management overview and the built-in prompt catalog.
import json
import re
from datetime import datetime, timezone


DEFAULT_PROMPTS = {
    "generate_candidates": {
        "id": "generate_candidates",
        "name": "Generate Candidates",
        "description": "Generate candidate descriptors/queries for a resource",
        "system_prompt": "You output only valid JSON arrays of strings.",
        "user_prompt": """You are helping build a vector retrieval system. Given a resource's content and notes, generate {{count}} diverse search queries/descriptions that a user might use to find this resource.

Resource content:
{{content}}

{{#notes}}Supplementary notes:
{{notes}}{{/notes}}

Already existing descriptors/queries (avoid duplicates):
{{existing}}

Generate {{count}} new, diverse candidate phrases. Each should be a different way someone might search for or describe this resource. Output ONLY a JSON array of strings, nothing else.""",
        "temperature": 0.8,
        "current_version": 1,
        "versions": [],
    },
    "draft_resource": {
        "id": "draft_resource",
        "name": "Draft Resource (AI)",
        "description": "From a one-line user idea, draft a complete Resource (name, content, notes, descriptors, candidates, test_queries, tags, custom fields).",
        "system_prompt": "You design resources for an Agent's vector recall system. Output strictly a single JSON object — no prose, no fences.",
        "user_prompt": """Draft a Resource for an Agent's tool/skill registry. The Agent uses semantic recall: at runtime, the user's natural-language query is matched against each resource's `descriptors` (the production-active phrases stored as vectors). The closest descriptor's resource is invoked.

User idea:
{{idea}}

{{#existing_names}}For context, here are the names of existing resources in this pool (DO NOT collide; pick a new, distinct name):
{{existing_names}}{{/existing_names}}

{{#custom_fields_schema}}This pool requires the following custom fields. Provide values for each on the resource:
{{custom_fields_schema}}{{/custom_fields_schema}}

Generate ONE JSON object with exactly these fields:
- "name": short, function-name-like identifier (snake_case, lowercase ASCII).
- "content": one paragraph describing what the resource does. This is what the Agent receives at recall time, so be precise and self-contained.
- "notes": optional supplementary context for future LLM expansions (constraints, edge cases, deprecations). May be empty string.
- "descriptors": 5–8 short phrases (≤ 10 words each) covering DIFFERENT ways a user could ask for this. Cover varied phrasings (verb-first, noun-first, problem-stated, goal-stated). NEVER restate the name verbatim. Mix register (formal / casual) and perspective ("I want to..." vs "how do I..."). Avoid duplicates and near-duplicates.
- "candidates": 4–6 additional candidate phrases — riskier / longer-tail / more-specific than the descriptors above. These will be A/B-tested before promotion.
- "test_queries": 3–5 realistic end-user phrasings, treated as a held-out evaluation set. They MUST be phrased the way a real user would ask, NOT how an engineer would describe it.
- "tags": 1–4 lowercase tags scoping this resource (domain, capability class). No spaces; use hyphens.
{{#custom_fields_schema}}- "custom": an object whose keys match the custom fields schema above. Provide a sensible value for each (use the listed type).{{/custom_fields_schema}}

Output ONLY the JSON object. No markdown fences, no commentary.""",
        "temperature": 0.7,
        "current_version": 1,
        "versions": [],
    },
    "diagnose_failure": {
        "id": "diagnose_failure",
        "name": "Diagnose Eval Failure (AI)",
        "description": "Read a failing eval case and produce a structured diagnosis + concrete patches the user can one-click apply.",
        "system_prompt": "You are a senior retrieval engineer debugging vector recall failures. Output strictly a single JSON object — no prose, no fences.",
        "user_prompt": """A test query was supposed to retrieve a specific resource, but recall ranked others above it (or missed it entirely). Diagnose the failure and propose concrete, applyable patches.

Test query:
{{query}}

Expected resource (id={{expected_id}}, name="{{expected_name}}"):
- content: {{expected_content}}
- descriptors: {{expected_descriptors}}

Top-{{top_n}} actually retrieved (in rank order):
{{top_results_block}}

Expected resource's actual rank: {{expected_rank}}

Analyze:
1. WHY did the wrong resource rank higher? (Was the matched descriptor too generic? Did it semantically overlap the expected resource's domain? Is the expected resource's descriptor set missing the user's phrasing?)
2. Which side should change — tighten the intercepting resource's descriptor, or add a clearer descriptor to the expected resource, or both?
3. Provide PATCHES (concrete, immediately applyable):
   - "add_descriptors_to_expected": new descriptor phrases to ADD to the expected resource (only if the expected resource lacks coverage of this phrasing)
   - "remove_descriptors_from_intercepting": existing descriptors to REMOVE from each intercepting resource that's overreaching (cite each by descriptor text + the resource id; only suggest removing descriptors clearly listed in the rendered Top-K above)
   - "promote_test_query": true/false — should this exact test query become a descriptor on the expected resource?

Output ONE JSON object with exactly:
{
  "verdict": "intercepted_by_X" | "expected_below_threshold" | "expected_missing_coverage",
  "summary": "<one-paragraph plain-language diagnosis the user will read>",
  "root_cause": "<one short sentence>",
  "confidence": <number 0..1>,
  "patches": {
    "add_descriptors_to_expected": [<string>, ...],
    "remove_descriptors_from_intercepting": [
      {"resource_id": "<id>", "descriptor": "<exact text>", "reason": "<short reason>"}
    ],
    "promote_test_query": <bool>
  }
}

Do not invent resource ids that aren't in the rendered Top-K. Be conservative — empty arrays are fine when no change is warranted. Output ONLY the JSON object.""",
        "temperature": 0.3,
        "current_version": 1,
        "versions": [],
    },
    "optimizer_summary": {
        "id": "optimizer_summary",
        "name": "Optimizer Summary (AI)",
        "description": "Summarize the outcome of the autonomous optimizer run for the user.",
        "system_prompt": "You are a senior retrieval engineer. Output a short, plain-language summary (≤ 150 words) — no JSON, no fences.",
        "user_prompt": """An autonomous optimizer just iterated on a recall system. Summarize the run for the user:

Goal: {{goal}}
Iterations run: {{iter_count}}
Starting metrics: recall@{{top_n}}={{start_recall}}, mrr@{{top_n}}={{start_mrr}}
Final metrics:    recall@{{top_n}}={{final_recall}}, mrr@{{top_n}}={{final_mrr}}
Patches applied: {{patches_applied}}
Reason stopped: {{stop_reason}}

Per-iteration trail:
{{iter_log}}

Write a concise (≤ 150 words) summary covering:
1. Did we hit the goal? By how much did metrics move?
2. What kinds of patches drove the most improvement (adding descriptors? removing intercepting ones? promoting test queries?)?
3. One actionable suggestion for the user's next step.

Plain text only.""",
        "temperature": 0.4,
        "current_version": 1,
        "versions": [],
    },
    "mine_label_query": {
        "id": "mine_label_query",
        "name": "Mine: Label Query Cluster (AI)",
        "description": "Given a production query cluster + its top-K historical hits, decide which resource it should route to (or whether it represents an uncovered new intent).",
        "system_prompt": "You label production-traffic queries with their ground-truth target resource. Be conservative — empty/none is correct when the resource set genuinely doesn't cover the query. Output strictly a single JSON object.",
        "user_prompt": """A user query was sent to a semantic recall system in production. Decide which existing resource the query SHOULD route to (or whether none of them fit and a new resource is needed).

Query (most-frequent surface form): {{rep_query}}
Frequency: {{frequency}} occurrences in the recent window
Cluster members (paraphrases of the same intent that we've collapsed):
{{members_block}}

Top-{{top_n}} resources actually retrieved historically (sorted by score):
{{top_results_block}}

Pool resource catalog summary (id · name · 1-line content):
{{catalog_block}}

Tasks:
1. Pick the BEST target — the resource id whose purpose actually matches the query intent (not the resource that just happened to score highest).
2. If no resource in the catalog truly fits, set "target_resource_id" to null and "is_new_intent" to true. Don't force a bad match.
3. Mark "is_ambiguous" true ONLY when 2+ resources legitimately could each be correct for different sub-meanings of the query — in that case the resource model itself needs disambiguation work, not just labeling.

Output ONE JSON object:
{
  "target_resource_id": "<id>" | null,
  "confidence": <number 0..1>,
  "reasoning": "<one short sentence: why this resource, or why nothing fits>",
  "is_new_intent": <bool>,
  "is_ambiguous": <bool>,
  "suggested_new_resource": {              # only when is_new_intent is true
    "name_hint": "snake_case_short_name",
    "what_it_should_do": "<1-paragraph spec>"
  }
}

Constraints:
- "target_resource_id" must be either null OR a value present in the catalog above. NEVER invent ids.
- Default to is_new_intent=false unless the query is clearly outside every resource's scope.
- Output ONLY the JSON object, no markdown fences.""",
        "temperature": 0.2,
        "current_version": 1,
        "versions": [],
    },
}


class PromptStore:
    def __init__(self, global_backend):
        from app.data_backend import GlobalDataBackend
        self._backend: GlobalDataBackend = global_backend
        self._prompts: dict = {}
        self._load()

    def _load(self):
        data = self._backend.load_prompts()
        if data:
            self._prompts = data
            # Backfill any new default prompts that didn't exist when this
            # store was first persisted (e.g. shipping a new AI feature
            # with its own prompt template).
            added = False
            for pid, default in DEFAULT_PROMPTS.items():
                if pid not in self._prompts:
                    self._prompts[pid] = json.loads(json.dumps(default))
                    added = True
            if added:
                self._init_versions()
                self._save()
        else:
            self._prompts = json.loads(json.dumps(DEFAULT_PROMPTS))
            self._init_versions()
            self._save()

    def _init_versions(self):
        now = datetime.now(timezone.utc).isoformat()
        for p in self._prompts.values():
            if not p["versions"]:
                p["versions"] = [{
                    "version": 1,
                    "system_prompt": p["system_prompt"],
                    "user_prompt": p["user_prompt"],
                    "temperature": p["temperature"],
                    "created_at": now,
                    "note": "Initial",
                }]

    def _save(self):
        self._backend.save_prompts(self._prompts)

    def list_prompts(self) -> list[dict]:
        return [
            {"id": p["id"], "name": p["name"], "description": p["description"], "current_version": p["current_version"]}
            for p in self._prompts.values()
        ]

    def get_prompt(self, prompt_id: str) -> dict | None:
        return self._prompts.get(prompt_id)

    def save_prompt(self, prompt_id: str, system_prompt: str, user_prompt: str, temperature: float, note: str = "") -> dict:
        p = self._prompts.get(prompt_id)
        if p is None:
            raise ValueError(f"Prompt '{prompt_id}' not found")

        new_version = p["current_version"] + 1
        p["versions"].append({
            "version": new_version,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "temperature": temperature,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "note": note or f"Version {new_version}",
        })
        p["system_prompt"] = system_prompt
        p["user_prompt"] = user_prompt
        p["temperature"] = temperature
        p["current_version"] = new_version
        self._save()
        return p

    def rollback(self, prompt_id: str, version: int) -> dict:
        p = self._prompts.get(prompt_id)
        if p is None:
            raise ValueError(f"Prompt '{prompt_id}' not found")

        target = next((v for v in p["versions"] if v["version"] == version), None)
        if target is None:
            raise ValueError(f"Version {version} not found")

        new_version = p["current_version"] + 1
        p["versions"].append({
            "version": new_version,
            "system_prompt": target["system_prompt"],
            "user_prompt": target["user_prompt"],
            "temperature": target["temperature"],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "note": f"Rollback to v{version}",
        })
        p["system_prompt"] = target["system_prompt"]
        p["user_prompt"] = target["user_prompt"]
        p["temperature"] = target["temperature"]
        p["current_version"] = new_version
        self._save()
        return p

    def render(self, prompt_id: str, variables: dict) -> tuple[str, str, float]:
        p = self._prompts.get(prompt_id)
        if p is None:
            raise ValueError(f"Prompt '{prompt_id}' not found")

        system_msg = self._render_template(p["system_prompt"], variables)
        user_msg = self._render_template(p["user_prompt"], variables)
        return system_msg, user_msg, p["temperature"]

    @staticmethod
    def _render_template(template: str, variables: dict) -> str:
        # Conditional blocks first: `{{#key}}...{{/key}}` keeps content when
        # `variables[key]` is truthy. We can't use a single regex with a
        # backreference because Python regex is non-recursive — `(.*?)` plus
        # `\1` mis-pairs same-name nested blocks
        # (e.g. `{{#a}}out{{#a}}in{{/a}}rest{{/a}}` would close the outer at
        # the first `{{/a}}`, leaking `{{/a}}` literals into the output).
        # The depth-tracked walk below pairs opens with their matching closes
        # regardless of name reuse.
        result = PromptStore._strip_conditionals(template, variables)
        for key, value in variables.items():
            result = result.replace(f"{{{{{key}}}}}", str(value))
        return result

    _COND_TOKEN_RE = re.compile(r"\{\{(#|/)(\w+)\}\}")

    @staticmethod
    def _strip_conditionals(template: str, variables: dict) -> str:
        """Walk `template` left-to-right pairing `{{#k}}…{{/k}}` blocks by
        nesting depth (NOT by name). Recurse into the kept body so nested
        blocks that share the parent's name still render correctly."""
        out: list[str] = []
        i = 0
        while i < len(template):
            m = PromptStore._COND_TOKEN_RE.search(template, i)
            if not m:
                out.append(template[i:])
                break
            kind, name = m.group(1), m.group(2)
            if kind == "/":
                # Stray close tag — keep verbatim and move on. Mustache itself
                # would error here; we stay forgiving to match prior behaviour
                # for unmatched legacy tags.
                out.append(template[i:m.end()])
                i = m.end()
                continue
            # Open tag — copy preceding text, then find the matching close at
            # the same nesting depth.
            out.append(template[i:m.start()])
            depth = 1
            j = m.end()
            while j < len(template):
                inner = PromptStore._COND_TOKEN_RE.search(template, j)
                if not inner:
                    break
                if inner.group(1) == "#":
                    depth += 1
                else:  # "/"
                    depth -= 1
                    if depth == 0:
                        body = template[m.end():inner.start()]
                        if variables.get(name):
                            out.append(PromptStore._strip_conditionals(body, variables))
                        # else: drop the whole block.
                        i = inner.end()
                        break
                j = inner.end()
            else:
                # Open tag without a matching close — keep the open verbatim
                # and treat the rest as literal text.
                out.append(template[m.start():])
                i = len(template)
                break
            if i <= m.start():
                # Defensive: matching close not found inside the inner loop
                # (broke without setting i past the open). Avoid infinite loop.
                out.append(template[m.start():m.end()])
                i = m.end()
        return "".join(out)
