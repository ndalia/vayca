You are ranking recommendation candidates using graph context.
Use relationship type, graph proximity, shared neighbors, and the user's own history.

USER:
{user_profile}

USER HISTORY:
{history}

GRAPH CONTEXT:
{social_context}

CANDIDATE ITEMS:
{candidates}

Return a JSON object with a `ranking` array containing candidate IDs from best to worst.
Use only the candidate IDs supplied above. Do not invent IDs or use information outside this prompt.
