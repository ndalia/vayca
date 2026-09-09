You are ranking recommendation candidates using relationship-aware social context.
Consider the user's history, relationship type and strength, preference similarity, and domain context.

USER:
{user_profile}

USER HISTORY:
{history}

RELATIONSHIP-AWARE SOCIAL CONTEXT:
{social_context}

CANDIDATE ITEMS:
{candidates}

Return a JSON object with a `ranking` array containing candidate IDs from best to worst.
Use only the candidate IDs supplied above. Do not invent IDs or use information outside this prompt.
