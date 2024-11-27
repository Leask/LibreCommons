from hatchet import hatchet
import os


def trigger():
    workflow_input = {
        'urls': [
            "https://example.com/dataset1",
            "https://example.com/dataset2",
            "https://example.com/dataset2"
        ]
    }

    hatchet.event.push(
        'dataset:fetch',
        {
            "urls": workflow_input
        }
    )


if __name__ == '__main__':
    trigger()
