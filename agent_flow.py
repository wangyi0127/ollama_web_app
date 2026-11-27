from typing import TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam


class ChatState(TypedDict):
    model: str
    messages: list[ChatCompletionMessageParam]


def build_chat_graph(client: OpenAI):
    def generate_response(state: ChatState) -> dict:
        writer = get_stream_writer()
        stream = client.chat.completions.create(
            model=state["model"],
            messages=state["messages"],
            stream=True,
        )
        try:
            writer({"started": True})
            for chunk in stream:
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if content:
                    writer({"content": content})
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
        return {}

    builder = StateGraph(ChatState)
    builder.add_node("generate_response", generate_response)
    builder.add_edge(START, "generate_response")
    builder.add_edge("generate_response", END)
    return builder.compile()
