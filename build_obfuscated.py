import compileall, os, shutil, zipfile
os.makedirs("dist", exist_ok=True)
compileall.compile_file("bot.py", cfile="dist/bot.pyc", quiet=1)
with open("dist/run.py", "w") as f:
    f.write("import os\nos.environ['PRBOT_LICENSE']='1'\nimport importlib.util\nspec=importlib.util.spec_from_file_location('bot','bot.pyc')\nmod=importlib.util.module_from_spec(spec)\nspec.loader.exec_module(mod)\nmod.main()\n")
with zipfile.ZipFile("dist/prsocial-bot-client.zip", "w") as z:
    z.write("dist/bot.pyc", "bot.pyc")
    z.write("dist/run.py", "run.py")
    z.write("requirements.txt", "requirements.txt")
print("dist/prsocial-bot-client.zip")
