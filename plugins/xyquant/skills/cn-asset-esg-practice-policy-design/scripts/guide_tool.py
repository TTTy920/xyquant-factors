"""Retrieve approved policy guides without loading unrelated chapters."""
import argparse,json
from pathlib import Path
from research_paths import research_root
ROOT=Path(__file__).resolve().parents[1]
GUIDES={'requirements':0,'conflicts-review-disclosure':1,'evaluation':2,'strategy-risk-climate':3,'governance':4}
def get_guide(topic):
 data=json.loads((research_root()/'references/user-approved-guides.json').read_text('utf-8'))
 return data['documents'][GUIDES[topic]]
def main():
 p=argparse.ArgumentParser();p.add_argument('topic',choices=['menu',*GUIDES]);a=p.parse_args()
 if a.topic=='menu':print((ROOT/'references/conversation-and-display.md').read_text('utf-8'))
 else:print(json.dumps(get_guide(a.topic),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
