"""每次发布独立的 entry 即在途代次，撤销索引不会丢失任务所有权。"""
import asyncio


class DiscoveryFlights(dict):
    def __init__(self):
        super().__init__()
        self.tasks = set()

    def start(self, key, entry, coro):
        self[key] = entry
        entry.task = asyncio.create_task(coro)
        self.tasks.add(entry.task)
        entry.task.add_done_callback(self.tasks.discard)

    async def release(self, key, entry):
        entry.users -= 1
        if not entry.users:
            if self.get(key) is entry:
                self.pop(key)
            if not entry.task.done():
                entry.task.cancel()
            await asyncio.gather(entry.task, return_exceptions=True)

    async def close(self):
        self.clear()
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
