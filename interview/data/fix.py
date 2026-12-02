p="app/grading/author.py"
s=open(p,encoding="utf-8").read()
NL=chr(10); BS=chr(92)
esc=BS+"n"
s=s.replace('split("'+NL+'")','split("'+esc+'")')
s=s.replace('return "'+NL+'".join(','return "'+esc+'".join(')
s=s.replace('seed_example(conn, slot, type_key) + "'+NL+'[이미','seed_example(conn, slot, type_key) + "'+esc+'[이미')
s=s.replace('쓰세요]'+NL+'" + existing_text','쓰세요]'+esc+'" + existing_text')
open(p,"w",encoding="utf-8").write(s)
