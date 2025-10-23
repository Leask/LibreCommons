from lib.arxiv import run_fetch_workflow


def run(name, file_path=None, source=None):
    return run_fetch_workflow(name, file_path=file_path, source=source)


__all__ = [
    'run',
]
