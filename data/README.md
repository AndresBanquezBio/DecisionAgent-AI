# Dataset sintético — DecisionAgent AI

Desde la raíz del repositorio, con Python 3.10 o superior:

```bash
python data/generate_synthetic.py
python data/generate_synthetic.py --seed 42 --requests 500 --out data/synthetic
python data/generate_synthetic.py --requests 12 --out data/fixtures/small
```

No requiere pip ni API. El destino predeterminado es `data/synthetic/` relativo al script. Regenerar reemplaza los archivos de ese destino. Utilizar un destino distinto para experimentar.

## Archivos

- `funds.sqlite`: cinco tablas, fuente analítica del agente (abrir en modo solo lectura).
- Cinco CSV UTF-8 con BOM: mismas filas, ordenadas por ID. Importes en pesos colombianos enteros, campos vacíos representan NULL.
- `manifest.json`: versión, seed, periodo, recuentos, supuestos y hash SHA-256.
- `validation/ground_truth.json`: agregados de referencia para evaluación; NO proporcionar al agente.
- `validation/integrity_report.json`: comprobaciones SQL y reconstrucción de caja.
- `fixtures/small/`: muestra de 12 pedidos del mismo generador para inspección manual; no pretende reproducir todos los patrones.

## Diccionario mínimo

| Tabla | Grano | Campos |
|---|---|---|
| organizations | organización | id, alias |
| funding_sources | fuente | id, alias, opening_balance_cop |
| requests | pedido | id, org_id, source_id, created_at, submitted_at, decided_at, status, requested_amount_cop, approved_amount_cop, revision_count |
| inflows | entrada efectiva | id, source_id, amount_cop, effective_at |
| disbursements | pago efectivo | id, request_id, amount_cop, effective_at, unique_reference |

Estados: `draft` (borrador), `pending` (pendiente), `approved` (aprobado), `rejected` (rechazado). No hay estado pagado separado: se deriva de los desembolsos. Una fuente por pedido; su asignación es hipotética desde creación. Fechas ISO de calendario, sin zona horaria, simuladas entre 2026-01-01 y 2027-01-01 (exclusivo). Las versiones se resumen en `revision_count`; no hay historial de importes ni partidas. Las aprobaciones parciales de importe y los pagos parciales son fenómenos distintos.

## Consultas independientes de revisión

```sql
SELECT status, COUNT(*) FROM requests GROUP BY status;
SELECT r.org_id, SUM(d.amount_cop) AS desembolsado
FROM disbursements d JOIN requests r ON r.id=d.request_id
GROUP BY r.org_id;
SELECT substr(decided_at,1,7) AS mes,
 AVG(julianday(decided_at)-julianday(submitted_at)) AS dias,
 COUNT(*) AS n
FROM requests WHERE status='approved' GROUP BY mes;
SELECT source_id, substr(effective_at,1,7) AS mes, SUM(amount_cop)
FROM inflows GROUP BY source_id, mes;
SELECT r.id, r.approved_amount_cop, COALESCE(p.paid,0) AS pagado,
 r.approved_amount_cop-COALESCE(p.paid,0) AS pendiente
FROM requests r LEFT JOIN
 (SELECT request_id, SUM(amount_cop) AS paid FROM disbursements GROUP BY request_id) p
 ON p.request_id=r.id WHERE r.status='approved';
```

En un notebook:

```python
import sqlite3
from pathlib import Path
import pandas as pd  # opcional para inspección
path = Path('data/synthetic/funds.sqlite')  # si estás en notebooks/, usar ../data/...
with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
    display(pd.read_sql_query('SELECT * FROM requests LIMIT 10', db))
```

## Supuestos y límites

El generador utiliza distribuciones lognormal (importe) y gamma (tiempo de revisión), probabilidades por organización, estacionalidad y cambios en segundo semestre. Las tasas, montos y fuentes son ficticios, no están calibrados con datos públicos ni del cliente. La caja nunca se hace negativa: pagos sin cobertura esperan una entrada; no hay política formal de priorización ni de reservas. Los compromisos pueden superar caja. No se modelan impuestos, reversos ni correcciones post-aprobación. No se infiere causalidad de los patrones. Los controles automáticos prueban coherencia interna, no representatividad empresarial. El usuario debe revisar pertinencia de magnitudes y supuestos. Las referencias de evaluación deben permanecer fuera de las herramientas del agente.
