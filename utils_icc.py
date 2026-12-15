import env_vars

def load_ctg(apk_name):
    ctg_path = f'{env_vars.icc_path}results/output/{apk_name}/CTGResult/{apk_name}_CTG.txt'
    targets = {}
    sources = {}

    with open(ctg_path, 'r') as file:
        lines = file.readlines()
        for i in range(len(lines)):
            if ' -> ' not in lines[i]:
                continue
            lines[i] = lines[i].strip()
            split = lines[i].split(' -> ')

            if split[0] not in targets:
                targets[split[0]] = set()
            else:
                targets[split[0]].add(split[1])
            if split[1] not in sources:
                sources[split[1]] = set()
            else:
                sources[split[1]].add(split[0])
    return targets, sources