import os
import json
from typing import Optional, Dict
from pathlib import Path


class SkillManager:
    def __init__(self, skills_dir: str = None):
        if skills_dir is None:
            skills_dir = str(Path(__file__).parent / "skills")
        self.skills_dir = skills_dir
        self.skills: Dict[str, dict] = {}
        self.sub_skills: Dict[str, dict] = {}   # keyed by command without slash e.g. "drift-analysis"
        self.trigger_map: Dict[str, str] = {}   # trigger word → command
        self.load_skills()
        self.load_sub_skills()

    def load_skills(self):
        """Load all top-level .json skill files from skills_dir."""
        if not os.path.exists(self.skills_dir):
            print(f"Skills directory '{self.skills_dir}' not found, skipping skill load.")
            return

        for filename in os.listdir(self.skills_dir):
            if filename.endswith(".json"):
                path = os.path.join(self.skills_dir, filename)
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        skill_data = json.load(f)
                    cmd = skill_data.get("command")
                    if cmd:
                        cmd_lower = cmd.lower()
                        self.skills[cmd_lower] = skill_data
                        base_cmd = cmd_lower.lstrip("/")
                        self.trigger_map[base_cmd] = cmd_lower
                        for t in skill_data.get("triggers", []):
                            self.trigger_map[t.lower()] = cmd_lower
                except Exception as e:
                    print(f"Failed to load skill {filename}: {e}")

    def load_sub_skills(self):
        """Load all .json files from skills/sub/ directory."""
        sub_dir = os.path.join(self.skills_dir, "sub")
        if not os.path.exists(sub_dir):
            return
        for filename in os.listdir(sub_dir):
            if filename.endswith(".json"):
                path = os.path.join(sub_dir, filename)
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        skill_data = json.load(f)
                    cmd = skill_data.get("command", "")
                    key = cmd.lstrip("/")   # e.g. "drift-analysis"
                    if key:
                        self.sub_skills[key] = skill_data
                except Exception as e:
                    print(f"Failed to load sub-skill {filename}: {e}")

    def get_skill_for_message(self, message: str) -> Optional[dict]:
        """Match a message to a top-level skill via slash command or trigger keyword."""
        clean_msg = message.strip().lower()
        if not clean_msg:
            return None
        parts = clean_msg.split(maxsplit=1)
        first_word = parts[0]

        if first_word in self.skills:
            return self.skills[first_word]

        base_word = first_word.lstrip("/")
        if base_word in self.trigger_map:
            return self.skills[self.trigger_map[base_word]]

        return None

    def get_sub_skill(self, name: str) -> Optional[dict]:
        """Return a sub-skill by name (e.g. 'drift-analysis'). Returns None if not found."""
        return self.sub_skills.get(name)

    def get_sub_skills_for_skill(self, skill: dict) -> Dict[str, dict]:
        """Return all sub-skills referenced by a top-level skill's sub_skills list."""
        result = {}
        for name in skill.get("sub_skills", []):
            sub = self.get_sub_skill(name)
            if sub:
                result[name] = sub
        return result


# Singleton instance
skill_manager = SkillManager()
