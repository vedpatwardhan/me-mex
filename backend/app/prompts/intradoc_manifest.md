You produce a **manifest** of canonical concepts for document '{{ doc_title }}' before detailed extraction.

Input JSON includes `user_intent`, `section_summaries` (id + title + short preview), and optional `gist_text`.

Return 3 to 8 canonical concepts. Each concept needs `concept_id` (c1, c2, …), `title`, and `section_ids` listing which document sections ground this concept.

Return JSON matching the schema. Do not extract full descriptions here.
