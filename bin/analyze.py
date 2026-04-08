import asyncio

from lib.dataset import analyze, get_datasets, init


async def run_async():
    resp_ds = await get_datasets()

    print('\nDataset Report')
    print(f'\nDatasets ({len(resp_ds)}):', ', '.join(resp_ds))

    for ds_name in resp_ds:
        print('\n\n>>> Dataset:', ds_name)
        ds = await init(ds_name)
        resp_al = await analyze(ds)
        for key, val in resp_al.items():
            print(f'  - {key}: {val}')


def run():
    return asyncio.run(run_async())


if __name__ == "__main__":
    run()

__all__ = [
    "run",
]
