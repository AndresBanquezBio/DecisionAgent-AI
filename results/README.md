# Resultados de desarrollo y evaluación

Los archivos de `pilot/` y `development/` corresponden a ejecuciones de desarrollo sobre el dataset sintético. Incluyen trazas de herramientas, respuestas, métricas de consumo y pruebas del verificador. No forman parte del conjunto experimental final.

- `pilot/`: comparación exploratoria de modelos y repetición de casos de desarrollo.
- `development/`: pruebas de contextualización, Decision Brief, verificación e integración.

Se conservan los resultados reproducibles que no contienen información privada. Antes de publicar nuevas ejecuciones, revisar los candidatos, preguntas, evidencias, trazas y metadatos. Los registros internos sin revisar deben guardarse en `results/private/`, `results/audit/` o `results/local/`, que no se versionan.

El registro local `api_budget.sqlite` y sus archivos auxiliares tampoco se versionan. Las referencias independientes de evaluación no deben entregarse al agente. Los futuros resultados experimentales se distinguirán de los casos de desarrollo.
