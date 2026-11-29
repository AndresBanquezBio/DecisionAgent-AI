# Condición A: baseline directo

La condición A utiliza el mismo GPT-6 Luna y el mismo perfil, pregunta, periodo y alcance autorizado que B. No dispone de tools, verificador factual ni reparación. Sí valida el formato JSON localmente para facilitar la evaluación; una cifra incorrecta puede pasar esa validación. `verified=False` siempre en A, no se utiliza para puntuar la evaluación común.

## Entradas
`evaluation.baseline.build_payload` lee SQLite en modo solo lectura y verifica el manifiesto de la versión sintética. Usa las familias de indicadores fijadas en `cases.json`, sin respuestas esperadas. Cada tabla tiene `columns`, `rows`, `date_field`; cada fila tiene un ID original estable.

| Tabla | Registros |
|---|---|
| submissions | Solicitud, organización, fuente, fecha de envío y monto solicitado |
| approvals | Solicitud, organización, fuente, fechas de envío y decisión, monto aprobado |
| decisions | Solicitud, organización, fuente, fecha de decisión y estado final |
| payments | Pago, solicitud, organización, fuente, fecha efectiva y monto |
| inflows | Entrada, fuente, fecha efectiva y monto |
| opening | Fuente y saldo inicial del dataset |

Se incluyen todas las filas autorizadas de las familias necesarias, sin agregados ni filtros por entidad inferidos de la pregunta. Para snapshots se incluye la historia desde el inicio hasta el corte; para flujos y decisiones se usa [inicio, fin). La fecha de envío se conserva para calcular duración. Las comparaciones usan el intervalo que contiene ambos periodos. A recibe el catálogo de definiciones sin cifras y el perfil común (adaptando lenguaje de tools a tablas estáticas). Se filtra por scope confiable antes de serializar, y no se incluyen saldos ni entradas globales para acceso organizacional parcial. No se leen `references.json` ni resultados B.

La selección por familia de columnas es una ayuda predefinida, no un resultado analítico ni una selección autónoma. Puede haber registros autorizados no pertinentes. A y B difieren deliberadamente en cómo reciben datos; no es una ablación de componentes.

## Salida
`run_baseline(case)` retorna `answer` (texto original completo, si lo hay), `raw_candidate`, `baseline_answer` (JSON validado o null), `status`, `format_valid`, `usage`, `latency_seconds`, hashes y conteos. Disposición: `answer`, `partial`, `abstain`, `deny`. `claims` contiene `label` (métrica, entidad, periodo, operación), `value`, `unit` y `references`. Referencias: `tabla:row_id`, o selector `tabla|org_id=ORG_A|source_id=F01|from=2026-01-01|to=2026-04-01` (filtros opcionales, fechas sobre date_field); `status` permitido cuando existe. Tabla sola representa todas sus filas. No se comprueba que la referencia sea correcta durante la generación; se comprobará en la evaluación independiente. Abstención/denegación: razón y referencias cuando correspondan, sin claims numéricos. `completed` indica formato aceptado, no éxito de tarea. `invalid_format`, `error`, `budget_exceeded` se registran sin repetir. Conservar candidato crudo, sin dar crédito por cifras no publicadas.

## Reproducción y presupuesto
```powershell
python -m evaluation.baseline --preflight
python -m unittest discover -s tests -p test_baseline.py -v
```
Ambos offline. Preflight construye los 20 prompts, cuenta filas y bytes, calcula SHA-256 y no trunca. Límite conservador de 200.000 bytes para el prompt completo; no equivale a tokenización exacta. Se registra hash de prompt/datos, modelo devuelto, costo estimado, tokens y latencia. Una llamada directa Chat Completions, temperatura 0, reasoning_effort none, máximo 900 tokens de salida, store=False, sin retries, timeout 25 s, BudgetGuard con máximo una llamada y USD 0,30 por ejecución; ledger acumulado compartido de USD 4. Si la API falla después de reservar, conservar reserva incierta. Sin cambio de modelo ni fallback. No se lee la clave para preflight.

Para probar en vivo antes del lote, usar una pregunta DEV (no EXP). No ejecutar las veinte tareas aquí: fase IX con run_plan y evaluador común. Confirmar suite, SDK, presupuesto y manifest final antes del lote. No ajustar A/B a resultados EXP. Tests con cliente simulado no prueban compatibilidad real de la API.
