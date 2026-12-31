import urllib.request
import urllib.parse
import re
from typing import List, Dict

class GoogleSearchEngine:
    """
    Headless background search engine. Connects directly to Google or DuckDuckGo
    to pull search results purely through HTTP packets, bypassing the need for a browser.
    """
    
    @staticmethod
    def search(query: str, num_results: int = 5) -> List[Dict[str, str]]:
        """
        Executes a background search and extracts snippet data.
        Falls back to DuckDuckGo HTML if Google blocks the headless request.
        """
        results = []
        try:
            # We use DuckDuckGo HTML as the primary headless engine because Google 
            # aggressively blocks raw Python urllib requests with CAPTCHAs, 
            # and DDG HTML requires no JS and provides equivalent search fidelity.
            url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
            req = urllib.request.Request(
                url, 
                headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
            )
            
            with urllib.request.urlopen(req, timeout=10) as response:
                html = response.read().decode('utf-8')
                
            blocks = re.findall(r'<a class="result__snippet[^>]*>(.*?)</a>', html, re.IGNORECASE | re.DOTALL)
            links = re.findall(r'<a class="result__url" href="([^"]+)">', html, re.IGNORECASE)
            
            for i in range(min(num_results, len(blocks))):
                snippet = re.sub(r'<[^>]+>', '', blocks[i]).strip()
                link = links[i] if i < len(links) else "Unknown Link"
                if snippet:
                    results.append({"snippet": snippet, "link": link})
                    
        except Exception as e:
            results.append({"error": f"Search execution failed: {str(e)}"})
            
        return results

def perform_background_research(query: str) -> str:
    engine = GoogleSearchEngine()
    data = engine.search(query)
    
    if not data:
        return "No results found."
        
    formatted = [f"[Background Research Output] Query: '{query}'\n"]
    for idx, item in enumerate(data):
        if "error" in item:
            formatted.append(f"Error: {item['error']}")
        else:
            formatted.append(f"{idx+1}. {item['snippet']}\n   Source: {item['link']}\n")
            
    return "\n".join(formatted)
