# Cold start

`PROVEN_ONLY` is the default policy. It gates normal results on quality and confidence, excludes `DISCOVERY` candidates, rejects permanently closed records, and allows fewer results than requested. A high rating with only a handful of reviews remains a low-confidence discovery signal rather than a proven recommendation.

The safe fallback is to broaden the request only when the user asks, or explain that fewer qualified options were found. The engine never pads a result set with weak candidates just to meet `limit`.
