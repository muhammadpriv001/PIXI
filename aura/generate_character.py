import asyncio, json, sys
from app import db, characters

# Usage: python generate_character.py '{\"name\":\"Luna\",\"type\":\"mage\",\"looks\":\"violet hair\",\"persona\":\"calm guide\"}'
async def main():
    db.init()
    brief = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {'name':'Nova','type':'companion','looks':'cute','persona':'friendly'}
    m = await characters.create_from_brief(brief)
    print(json.dumps({'ok':True,'id':m['id'],'folder':str((__import__('app.config',fromlist=['config']).config.AVATARS / m['id'])),'sheet':m['sheet']}, ensure_ascii=False))

if __name__ == '__main__':
    asyncio.run(main())
