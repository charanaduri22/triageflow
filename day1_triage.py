from openai import OpenAI

# 1. Connect to your local Ollama server (100% free, runs on your laptop)
client = OpenAI(
    base_url="http://localhost:11434/v1",
    api_key="ollama",  # Required by the library, ignored locally by Ollama
)

MODEL_NAME = "qwen2.5-coder:3b"

# 2. A messy incoming customer message
ticket = """
Hi team, I ordered a mechanical keyboard 9 days ago (Order #KB-8841) and it still 
hasn't arrived. Today is my brother's birthday so I had to buy one locally instead. 
Please cancel this order and refund my $145 right away, otherwise I'm filing a 
chargeback with my bank! - Rahul
"""

# 3. Token-efficient prompt: short instructions + tight JSON keys save output tokens
system_prompt = (
    "Extract ticket data as compact JSON only. "
    "Keys: cat (refund|bug|billing|other), urg (low|med|high), "
    "oid (string or null), amt (number or 0), risk (bool: true if refund>100 or legal/chargeback threat)."
)

# 4. Call the model
response = client.chat.completions.create(
    model=MODEL_NAME,
    temperature=0,  # 0 = deterministic, consistent answers (best for automation)
    response_format={"type": "json_object"},  # Forces valid JSON output
    messages=[
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": ticket.strip()},
    ],
)

# 5. Print the result and exact token telemetry
output = response.choices[0].message.content
in_tokens = response.usage.prompt_tokens
out_tokens = response.usage.completion_tokens

# Estimate what this same call would cost on a budget cloud model (~$0.15/1M in, $0.60/1M out)
est_cloud_cost = (in_tokens * 0.15 / 1_000_000) + (out_tokens * 0.60 / 1_000_000)

print("--- TRIAGE RESULT ---")
print(output)
print("\n--- TOKEN TELEMETRY ---")
print(f"Input tokens:  {in_tokens}")
print(f"Output tokens: {out_tokens}")
print("Local cost:    $0.000000")
print(f"Est. cloud cost if scaled: ${est_cloud_cost:.6f} per ticket")