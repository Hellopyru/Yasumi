import sys
import os
import yaml
import time

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from core.llm import LLMClient
from core.ai_router import IntelligentRouter

def main():
    print("=========================================")
    print("YASUMI AI CACHE WARMING & TRAINING HARNESS")
    print("=========================================")
    
    with open(os.path.join(ROOT_DIR, "config.yaml"), "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    
    llm = LLMClient(
        base_url=cfg["engine"]["base_url"],
        model=cfg["engine"]["model"],
        embed_model=cfg["engine"]["embed_model"]
    )
    
    router = IntelligentRouter(llm)
    
    training_data = [
        "automate opening spotify to play jazz, then message ana on instagram that I am listening to jazz",
        "search the web for the latest advancements in quantum computing and summarize the top 3 results",
        "open the notes app, find my grocery list, and add milk and eggs to it",
        "Who is Ana Julia and Rudra Narayan?",
        "what time is it in Tokyo right now?",
        "tell me a joke about a computer and a dog",
        "list all the files in my downloads folder that were created today",
        "open the utilities folder and tell me what's inside",
        "send an email to my boss saying I will be late due to traffic",
        "play my favorite playlist on spotify and set volume to 50%",
        "explore the desktop directory and read the file named todo.md",
        "if I have 5 apples and eat 2, then buy 3 more, how many apples do I have?",
        "automate the process of opening my browser, navigating to github, and checking my notifications",
        "what is the weather like in New York tomorrow?",
        "read the file user_data.json and tell me the value of the 'email' key"
    ]
    
    print(f"\n[PHASE 1] COLD RUN (LLM INFERENCE) - Training dataset size: {len(training_data)}")
    cold_times = []
    
    for i, p in enumerate(training_data):
        print(f"  Training sample {i+1}/{len(training_data)}: '{p[:40]}...'")
        t0 = time.time()
        d = router.process(p, tools={"send_message", "play_spotify", "app_search", "web_search", "answer_online", "read_file", "list_folder"}, online=True)
        t1 = time.time()
        elapsed = t1 - t0
        cold_times.append(elapsed)
        print(f"    -> Routed to: {d.branch} in {elapsed:.3f}s")
        
    avg_cold = sum(cold_times) / len(cold_times)
    
    print(f"\n[PHASE 2] WARM RUN (HEURISTIC MEMORY HIT)")
    warm_times = []
    
    for i, p in enumerate(training_data):
        print(f"  Testing sample {i+1}/{len(training_data)}: '{p[:40]}...'")
        t0 = time.time()
        d = router.process(p, tools={"send_message", "play_spotify", "app_search", "web_search", "answer_online", "read_file", "list_folder"}, online=True)
        t1 = time.time()
        elapsed = t1 - t0
        warm_times.append(elapsed)
        print(f"    -> Routed to: {d.branch} in {elapsed:.4f}s")
        
    avg_warm = sum(warm_times) / len(warm_times)
    
    print("\n=========================================")
    print("TRAINING REPORT METRICS")
    print("=========================================")
    print(f"Total Queries Processed: {len(training_data) * 2}")
    print(f"Average Cold Latency (LLM Inference): {avg_cold:.3f} seconds")
    print(f"Average Warm Latency (Heuristic Cache): {avg_warm:.4f} seconds")
    print(f"Performance Improvement: {(avg_cold / avg_warm):.1f}x Faster")
    print("=========================================\n")

if __name__ == "__main__":
    main()
