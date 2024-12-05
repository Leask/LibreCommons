from hatchet_sdk import ConcurrencyExpression, ConcurrencyLimitStrategy, Hatchet


def logs(ctx, msg, task_id=None):
    if task_id:
        msg = f'[{task_id}]: {msg}'
    print(msg)
    ctx.log(msg)


hatchet = Hatchet()  # debug=True


__all__ = [
    'ConcurrencyExpression',
    'ConcurrencyLimitStrategy',
    'hatchet',
    'logs',
]
