# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy==2.5.5"]
# ///
"""Run with uv run transformer.py. The only dependency is NumPy."""
import numpy as np

animals = [("rabbit", "coniglio"), ("dog", "cane"),
           ("cat", "gatto"), ("horse", "cavallo")]
fruit = [("bananas", "banane"), ("apples", "mele"),
         ("pears", "pere"), ("strawberries", "fragole")]
train, test = [], []
for i, (animal, animale) in enumerate(animals):
    for j, (food, cibo) in enumerate(fruit):
        pair = (f"My {animal} likes {food} ->",
                f"Al mio {animale} piacciono le {cibo} <end>")
        (test if i == j else train).append(pair)

words = sorted({w for pair in train for s in pair for w in s.split()})
index = {w: i for i, w in enumerate(words)}


def encode(sentence):
    return [index[w] for w in sentence.split()]


# Four query heads. Each pair shares one key head and one value head.
D, H, G = 32, 4, 2
d, copies = D // H, H // G
rng = np.random.default_rng(2026)


def matrix(rows, cols):
    return rng.standard_normal((rows, cols)) / np.sqrt(rows)


p = dict(E=matrix(len(words), D), Q=matrix(D, D), K=matrix(D, G*d),
         V=matrix(D, G*d), O=matrix(D, D), gate=matrix(D, 2*D),
         up=matrix(D, 2*D), down=matrix(2*D, D))


def softmax(x):
    e = np.exp(x - x.max(axis=-1, keepdims=True))
    return e / e.sum(axis=-1, keepdims=True)


def rms(x):
    return np.sqrt((x*x).mean(axis=-1, keepdims=True) + 1e-6)


def rms_backward(x, dy):
    y = x / rms(x)
    return (dy - y * (dy*y).mean(axis=-1, keepdims=True)) / rms(x)


def rotate(x, start=0, sign=1):
    # Rotate each adjacent pair of coordinates. Transpose by negating the angle.
    pos = start + np.arange(x.shape[2])
    angle = sign * pos[:, None] / 10000**(np.arange(0, d, 2) / d)
    c, s = np.cos(angle), np.sin(angle)
    a, b = x[..., ::2], x[..., 1::2]
    return np.stack((a*c - b*s, a*s + b*c), axis=-1).reshape(x.shape)


def model(ids, targets=None, cache=None):
    B, T = ids.shape
    start = 0 if cache is None else cache[0].shape[2]

    def heads(x):
        return x.reshape(B, T, -1, d).transpose(0, 2, 1, 3)

    def merge(x):
        return x.transpose(0, 2, 1, 3).reshape(B, T, -1)

    x = p["E"][ids]
    a = x / rms(x)
    q = rotate(heads(a @ p["Q"]), start)
    k = rotate(heads(a @ p["K"]), start)
    v = heads(a @ p["V"])
    if cache is not None:
        k = np.concatenate((cache[0], k), axis=2)
        v = np.concatenate((cache[1], v), axis=2)
    # Store only the two distinct key/value heads in the cache.
    keys = k.repeat(copies, axis=1)
    values = v.repeat(copies, axis=1)
    scores = q @ keys.swapaxes(-1, -2) / np.sqrt(d)
    future = np.arange(start + T) > start + np.arange(T)[:, None]
    weights = softmax(np.where(future, -np.inf, scores))
    context = merge(weights @ values)
    h = x + context @ p["O"]

    # SwiGLU and a second residual connection.
    b = h / rms(h)
    gate, up = b @ p["gate"], b @ p["up"]
    sigmoid = 1 / (1 + np.exp(-gate))
    hidden = (gate * sigmoid) * up
    z = h + hidden @ p["down"]
    out = z / rms(z)
    logits = out @ p["E"].T
    if targets is None:
        return logits, (k, v), weights

    # Train on complete sequences. Only score the Italian tokens and <end>.
    assert cache is None
    use = targets != -1
    prob = softmax(logits[use])
    rows = np.arange(len(prob))
    loss = -np.log(prob[rows, targets[use]]).mean()
    prob[rows, targets[use]] -= 1
    dl = np.zeros_like(logits)
    dl[use] = prob / len(prob)

    def product(left, right):
        # Sum the outer products over the batch and positions.
        return left.reshape(B*T, -1).T @ right.reshape(B*T, -1)

    g = {"E": product(dl, out)}
    dz = rms_backward(z, dl @ p["E"])
    g["down"] = product(hidden, dz)
    dhidden = dz @ p["down"].T
    dup = dhidden * gate * sigmoid
    dgate = dhidden * up * sigmoid * (1 + gate * (1 - sigmoid))
    g["gate"], g["up"] = product(b, dgate), product(b, dup)
    db = dgate @ p["gate"].T + dup @ p["up"].T
    dh = dz + rms_backward(h, db)

    # Back through the output projection, weighted sum and row-wise softmax.
    g["O"] = product(context, dh)
    dc = heads(dh @ p["O"].T)
    dw = dc @ values.swapaxes(-1, -2)
    ds = weights * (dw - (weights*dw).sum(axis=-1, keepdims=True))
    ds /= np.sqrt(d)

    def unshare(x):
        return x.reshape(B, G, copies, T, d).sum(axis=2)

    dq = merge(rotate(ds @ keys, sign=-1))
    dk = merge(rotate(unshare(ds.swapaxes(-1, -2) @ q), sign=-1))
    dv = merge(unshare(weights.swapaxes(-1, -2) @ dc))
    da = np.zeros_like(a)
    for name, grad in zip(("Q", "K", "V"), (dq, dk, dv)):
        g[name] = product(a, grad)
        da += grad @ p[name].T
    # E is also the input table. Accumulate every occurrence of each word.
    np.add.at(g["E"], ids, dh + rms_backward(x, da))
    return loss, g


def check_gradients(x, y):
    # One directional derivative per parameter matrix, before training.
    _, grad = model(x, y)
    eps = 1e-5
    errors = []
    for name, w in p.items():
        direction = rng.standard_normal(w.shape)
        direction /= np.linalg.norm(direction)
        original = w.copy()
        w[:] = original + eps * direction
        plus, _ = model(x, y)
        w[:] = original - eps * direction
        minus, _ = model(x, y)
        w[:] = original
        errors.append(abs((plus - minus)/(2*eps) - (grad[name]*direction).sum()))
    assert max(errors) < 1e-7
    print(f"Maximum absolute gradient error ({len(errors)} directions): {max(errors):.2e}")


def fit(steps=200):
    data = np.array([encode(source) + encode(target) for source, target in train])
    x, y = data[:, :-1], data[:, 1:].copy()
    y[:, :len(encode(train[0][0])) - 1] = -1
    check_gradients(x, y)
    m = {name: np.zeros_like(w) for name, w in p.items()}
    v = {name: np.zeros_like(w) for name, w in p.items()}
    for t in range(steps + 1):
        loss, grad = model(x, y)
        if t in (0, 10, 50, steps):
            print(f"After {t:3} updates, loss = {loss:.6f}")
        if t == steps:
            break
        # Adam, including the correction for starting both averages at zero.
        for name, w in p.items():
            m[name] = 0.9*m[name] + 0.1*grad[name]
            v[name] = 0.999*v[name] + 0.001*grad[name]**2
            mean = m[name] / (1 - 0.9**(t+1))
            variance = v[name] / (1 - 0.999**(t+1))
            w -= 0.005 * mean / (np.sqrt(variance) + 1e-8)


def translate(prompt):
    ids, cache = encode(prompt), None
    answer = []
    for _ in range(12):
        logits, cache, _ = model(np.array([ids]), cache=cache)
        token = int(logits[0, -1].argmax())
        answer.append(words[token])
        if words[token] == "<end>":
            break
        ids = [token]
    return " ".join(answer)


if __name__ == "__main__":
    print(sum(w.size for w in p.values()), "parameters")
    fit()
    for label, pairs in [("Training", train), ("Held out", test)]:
        correct = 0
        for prompt, expected in pairs:
            answer = translate(prompt)
            correct += answer == expected
            if pairs is test:
                print(prompt, answer)
        print(f"{label}: {correct}/{len(pairs)} exact")

    prompt = test[0][0]
    wrong_order = "My bananas likes rabbit ->"
    print(wrong_order, translate(wrong_order))

    # Compare a full, masked pass to decoding one token at a time.
    tokens = encode(prompt + " " + translate(prompt))
    full, _, weights = model(np.array([tokens[:-1]]))
    cache = None
    for i, token in enumerate(tokens[:-1]):
        step, cache, _ = model(np.array([[token]]), cache=cache)
        np.testing.assert_allclose(step[0, 0], full[0, i], atol=1e-10, rtol=0)
    print(len(tokens)-1, "cached positions agree with the full pass")

    # Which heads look at 'bananas' when 'le' predicts the next word?
    print("Attention to bananas:", weights[0, :, 9, 3].round(3))
    for food in ("bananas", "apples"):
        prefix = f"My rabbit likes {food} -> Al mio coniglio piacciono le"
        logits, _, _ = model(np.array([encode(prefix)]))
        prob = softmax(logits[0, -1])
        print(f"{food:7}  P(banane)={prob[index['banane']]:.5f}  "
              f"P(mele)={prob[index['mele']]:.5f}")
