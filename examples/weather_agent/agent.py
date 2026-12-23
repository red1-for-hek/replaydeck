"""A small agent that answers "Do I need an umbrella?" using two tools.

    python examples/weather_agent/agent.py --model scripted-careful

The ``scripted-*`` models are fixed scripts, not AI, so the example needs no key and no download.
Any other name is sent to an OpenAI-compatible server, by default a local Ollama:

    python examples/weather_agent/agent.py --model llama3.2
"""

import argparse
import json
import os

import openai
from scripted_model import ScriptedModel

import replaydeck

MAX_STEPS = 6


@replaydeck.tool
def get_forecast(city: str) -> dict[str, object]:
    """Stands in for a real weather API. The message shows when a tool really runs."""
    print(f"  [tool] get_forecast({city})")
    return {"city": city, "rain_chance": 0.8, "temperature_c": 27}


@replaydeck.tool
def get_alerts(city: str) -> list[str]:
    """Stands in for a real alert service."""
    print(f"  [tool] get_alerts({city})")
    return ["Street flooding expected after 18:00"]


TOOLS = {"get_forecast": get_forecast, "get_alerts": get_alerts}
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    }
    for name, description in [
        ("get_forecast", "Weather forecast for a city"),
        ("get_alerts", "Official weather alerts for a city"),
    ]
]


def make_client(model: str) -> openai.OpenAI:
    """Create an ordinary OpenAI client. ``http_client`` is the only replaydeck part."""
    scripted = ScriptedModel() if model.startswith("scripted-") else None
    return openai.OpenAI(
        base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"),
        api_key=os.environ.get("OPENAI_API_KEY", "unused"),
        http_client=replaydeck.http_client(transport=scripted),
    )


def run_agent(city: str, model: str) -> str:
    """Let the model call tools until it gives an answer."""
    client = make_client(model)
    messages = [
        {"role": "system", "content": "Check the forecast and any alerts before you answer."},
        {"role": "user", "content": f"Do I need an umbrella in {city} today?"},
    ]
    for _ in range(MAX_STEPS):
        response = client.chat.completions.create(
            model=model, messages=messages, tools=TOOL_SCHEMAS, temperature=0
        )
        message = response.choices[0].message
        if not message.tool_calls:
            return message.content or ""
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            result = TOOLS[call.function.name](**json.loads(call.function.arguments))
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)}
            )
    return "I could not finish within the step limit."


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--city", default="Dhaka")
    parser.add_argument("--model", default="scripted-careful")
    options = parser.parse_args()
    print(run_agent(options.city, options.model))
