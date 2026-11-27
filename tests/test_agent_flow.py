import unittest
from types import SimpleNamespace

from ollama_web_app.agent_flow import build_chat_graph


class FakeOpenAIStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        return iter(self.chunks)

    def close(self):
        self.closed = True


class FakeCompletions:
    def __init__(self, stream):
        self.stream = stream
        self.request = None

    def create(self, **request):
        self.request = request
        return self.stream


class AgentFlowTests(unittest.TestCase):
    def test_graph_forwards_model_messages_and_streams_tokens(self):
        stream = FakeOpenAIStream(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content="你好"))
                    ]
                ),
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content="！"))
                    ]
                ),
            ]
        )
        completions = FakeCompletions(stream)
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )
        messages = [
            {"role": "system", "content": "system"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "analyze"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
                ],
            },
        ]

        graph = build_chat_graph(client)
        events = list(
            graph.stream(
                {"model": "local-model", "messages": messages},
                stream_mode="custom",
            )
        )

        self.assertEqual(completions.request["model"], "local-model")
        self.assertEqual(completions.request["messages"], messages)
        self.assertTrue(completions.request["stream"])
        self.assertEqual(
            events,
            [
                {"started": True},
                {"content": "你好"},
                {"content": "！"},
            ],
        )
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
