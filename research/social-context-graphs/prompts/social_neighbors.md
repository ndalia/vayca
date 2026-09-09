You are ranking recommendation candidates using the user's history and direct social context.

USER:
{user_profile}

USER HISTORY:
{history}

SOCIAL CONTEXT:
{social_context}

CANDIDATE ITEMS:
{candidates}

Return a JSON object with a `ranking` array containing candidate IDs from best to worst.
Use only the candidate IDs supplied above. Do not invent IDs or use information outside this prompt.
