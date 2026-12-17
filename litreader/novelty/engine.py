"""Bounded checkpoint steps; the shared scheduler runs one generation at a time."""


def step(flow,s):
    if s['phase']=='decomposing':
        inputs={k:s[k] for k in ('proposition','scope_in','scope_out','year_from','year_to')}
        result=flow.generate(s,'novelty_decompose',inputs)
        if result:
            flow.save(s['id'],s['revision'],decomposition=result,phase='retrieving',error=None)
            if s.get('clarify_first'):
                from .clarification import begin
                begin(flow,s['id'],s['revision'],automatic=True)
        return
    if s['phase']=='clarifying':
        from .clarification import step as clarify
        clarify(flow,s);return
    if s['phase']=='assessing':
        from .assessment import step as assess
        assess(flow,s);return
    from .work import step_work
    step_work(flow,s)
