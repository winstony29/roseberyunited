# KCDD

Kan Cheong Delivery Driver challenge implementation.

## Run the HTTP endpoint

```bash
python3 -m KCDD.server --host 0.0.0.0 --port 8000
```

Endpoint:

```text
POST /kan-cheong-delivery-driver
```

Request body is the challenge batch map:

```json
{
  "case_1": { "...": "one case input" },
  "case_2": { "...": "another case input" }
}
```

## Run from stdin

```bash
python3 -m KCDD.solver < request.json
```

The stdin runner accepts either a single case or the batch map.

## Test

```bash
python3 -m unittest KCDD.test_solver
```
