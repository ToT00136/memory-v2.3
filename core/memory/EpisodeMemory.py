"""Reference-only episode association: no synthetic chat summaries."""
import re
class EpisodeMemory:
    @staticmethod
    def topic(item, cited_text=None):
        if not isinstance(cited_text,str): return None
        candidate=item.get('topicKey')
        if not isinstance(candidate,str) or not candidate.strip():
            # Accept a literal topic label only when repeated verbatim in the cited source.
            m=re.search(r'(?:主题|topic)\s*[:：]\s*([^，。;；\n]{1,40})',cited_text,re.I)
            candidate=m.group(1).strip() if m else None
        if not candidate:
            slot=item.get('slot')
            return 'field:'+slot if slot in {'study_language','skill_learning','diet_preference','reply_style','current_project','sleep_schedule','work_schedule'} else None
        return candidate.casefold() if candidate.casefold() in cited_text.casefold() else None
