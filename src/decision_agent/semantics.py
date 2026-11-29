import unicodedata

COVERAGE_RULE = """REGLAS SEMÁNTICAS OBLIGATORIAS:
- Para cobertura de compromisos usa query_metrics con commitment_coverage.
  Este indicador es caja / compromisos pendientes al mismo corte y fuente.
  No uses pending_disbursement por sí solo para decidir qué fuente tiene menor cobertura.
- Para explicar las cifras consulta además cash_balance y pending_disbursement
  en la misma llamada (hasta tres métricas); para comparar fuentes agrupa por source.
- Cobertura inferior a 1: caja insuficiente para pagar todos los compromisos actuales.
  Cobertura superior a 1 es válida; si es null no hay ratio definido.
- No recomendar aumentar compromisos sin comprobar caja. No inferir causas ni disponibilidad futura.
- Antes de finalizar, comprueba si las métricas solicitadas realmente responden la pregunta.
"""


def coverage_evidence_missing(question, evidence, trace):
    """Recognize explicit coverage-of-commitments requests, then require a returned ratio.

    Intentionally narrow lexical gate: not a proof of ranking, period, scope,
    completeness or correctness of the final prose. No forced tool calls.
    """
    q = ''.join(c for c in unicodedata.normalize('NFKD', question.casefold())
                if not unicodedata.combining(c))
    if not (('cobertura' in q and 'compromis' in q) or
            ('coverage' in q and 'commitment' in q)):
        return False
    for step in trace:
        if step.get('status') != 'ok':
            continue
        result = evidence.get(step.get('evidence_id'), {}).get('result', {})
        if result.get('status') != 'ok' or result.get('truncated'):
            continue
        if any(row.get('metric') == 'commitment_coverage' and row.get('value') is not None
               for row in result.get('rows', [])):
            return False
    return True
