"""A tiny agent for tests: a model that may call one tool per turn, then answers."""

import json

import replaydeck
from tests.fake_api import FakeServer, completion

ran = []


@replaydeck.tool
def look_up(city):
    ran.append(city)
    return {"city": city, "rain": 0.8}


def ask(city):
    """A model turn that calls the tool."""
    return completion(None, [("look_up", json.dumps({"city": city}))], "tool_calls")


def run_agent(*responses, model="model-a", question="Umbrella?"):
    """Run the agent against a fake server that gives these answers. Returns the last answer."""
    server = FakeServer(*responses)
    messages = [{"role": "user", "content": question}]
    with replaydeck.http_client(transport=server) as client:
        while True:
            body = {"model": model, "messages": messages}
            answer = client.post("http://model.test/v1/chat/completions", json=body)
            answer.raise_for_status()
            message = answer.json()["choices"][0]["message"]
            messages = [*messages, message]
            if not message.get("tool_calls"):
                return message["content"], len(server.requests)
            for call in message["tool_calls"]:
                result = look_up(**json.loads(call["function"]["arguments"]))
                content = json.dumps(result)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
