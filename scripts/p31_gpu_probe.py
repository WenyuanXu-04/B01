import torch

print("count", torch.cuda.device_count())
for i in range(torch.cuda.device_count()):
    p = torch.cuda.get_device_properties(i)
    print(i, p.name, p.uuid, round(p.total_memory / 2**30, 1))
