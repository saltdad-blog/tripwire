# API conventions — shop-api

- JSON error shape: `{"error": {"code": "...", "message": "..."}}`
- Money fields are strings with 2 decimals (`"19.90"`), never floats.
- Pydantic v2 models live in `api/schemas.py`; use `model_validate`.
- New order fields are additive and nullable; the API field name matches the DB column (`discount_code`).
