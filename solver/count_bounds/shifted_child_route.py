"""Conditional child-word assembly from overlapping native vector stores.

Producer contract: each packet has two live alternatives at offsets 0 and 1.
Other vector source lanes may contain independent arbitrary values. The
caller supplies the actual packed scratch ports, predicate-selected address
ports, and physical acquisition/cover epoch. Native register allocation
remains outside this local alternative.
"""

from .memory_effects import Base, Case, Epoch, Load, Loaded, Route, Store


def shifted_children(sites, width, *, preserve=True, bank="bank", word_names=None):
    """Construct ordered independent child muxes sharing one memory frame.

    Each site contributes its own width-lane result observation. A single
    pair of native loads saves the frame before all sites, and a single pair
    of stores restores it at the end. With preserve=False the caller must
    attest sufficient discard permission, which the effect checker enforces.
    """
    if type(width) is not int or width < 2 or width % 2:
        raise ValueError(
            "shifted packet assembly requires a positive even vector width"
        )
    sites = tuple(sites)
    if (
        not sites
        or len(sites) != len(set(sites))
        or any(not isinstance(s, str) or not s for s in sites)
    ):
        raise ValueError("expected distinct nonempty site names")
    left = Base(bank, -1)
    right = Base(bank, width - 1)
    acquire = (
        ((Load("frame.left", left, width), Load("frame.right", right, width)),)
        if preserve
        else ()
    )
    release = ()
    if preserve:
        release = (
            tuple(
                Store(
                    "restore." + side,
                    addr,
                    tuple(Loaded("frame." + side, i) for i in range(width)),
                )
                for side, addr in (("left", left), ("right", right))
            ),
        )
    bodies = []
    axes = {}
    inputs = []
    outputs = {}
    for site in sites:
        vector_stores = []
        odd_stores = []
        selected = []
        for i in range(width):
            key = f"{site}.test{i}"
            axes[key] = 2
            fields = tuple(
                f"{site}.packet{i}[{lane}]"
                for lane in range(width if i % 2 == 0 else 2)
            )
            if word_names is not None:
                fields = tuple(word_names[w] for w in fields)
            inputs.extend(fields)
            address = Base(bank, i)
            selected.append(Case(key, fields[:2]))
            if i % 2 == 0:
                ptr = Case(key, (address, Base(bank, i - 1)))
                vector_stores.append(Store(site + f".wide{i}", ptr, fields))
            else:
                ptr = Case(key, (Base(bank, width), address))
                odd_stores.append(
                    (
                        Store(site + f".default{i}", address, (fields[0],)),
                        Store(site + f".override{i}", ptr, (fields[1],)),
                    )
                )
        obs = f"{site}.result"
        body = (
            tuple(
                tuple(vector_stores[i : i + 2]) for i in range(0, len(vector_stores), 2)
            )
            + tuple(odd_stores)
            + ((Load(obs, Base(bank), width),),)
        )
        bodies.append(body)
        outputs[obs] = tuple(selected)
    return Route(
        axes,
        tuple(dict.fromkeys(inputs)),
        Epoch(acquire, tuple(bodies), release),
        outputs,
    )


def register_shifted_children(
    id,
    sites,
    *,
    window,
    width,
    true_addresses,
    false_addresses,
    machine,
    preserve=True,
    bank="bank",
    setup=(),
    case_limit=4096,
    compositional=False,
):
    """Return a checked epoch and native VSELECT address producers.

    sites maps each site name to (packet ports, predicate-vector port, result
    port). true_addresses and false_addresses are prepared vectors. The caller
    must bind or produce the exact per-lane targets of shifted_children. They
    may be shared by all sites in the epoch. Each packet port denotes its
    original contiguous native scratch window.
    """
    from .memory_provider import Operand, checked_provider
    from .providers import Port, Provider, Work

    canonical = {}
    word_names = {}
    inputs = {}
    addresses = {}
    outputs = {}
    ptr_producers = []
    addresses[Base(bank)] = Operand(false_addresses, 0)
    if preserve:
        addresses[Base(bank, -1)] = Operand(true_addresses, 0)
        addresses[Base(bank, width - 1)] = Operand(true_addresses, width - 1)
    for name, (packets, predicate, result) in sites.items():
        if len(packets) != width:
            raise ValueError("expected one physical packet port per output lane")
        ptr = Port(f"{id}:{name}:addresses", "selected-address-vector")
        ptr_producers.append(
            Provider(
                f"{id}:{name}:vselect",
                (predicate, true_addresses, false_addresses),
                (ptr,),
                Work(flow=1),
            )
        )
        outputs[name + ".result"] = result
        for lane, packet in enumerate(packets):
            ref = packet if isinstance(packet, Operand) else Operand(packet)
            for word in range(width if lane % 2 == 0 else 2):
                item = Operand(ref.port, ref.lane + word)
                label = f"{name}.packet{lane}[{word}]"
                word_names[label] = canonical.setdefault(item, label)
                inputs[word_names[label]] = item
            base = Base(bank, lane)
            if lane % 2:
                arms = (Base(bank, width), base)
                addresses[base] = Operand(true_addresses, lane)
            else:
                arms = (base, Base(bank, lane - 1))
            addresses[Case(f"{name}.test{lane}", arms)] = Operand(ptr, lane)
    route = shifted_children(
        sites, width, preserve=preserve, bank=bank, word_names=word_names
    )
    registration = checked_provider(
        id,
        route,
        window=window,
        inputs=inputs,
        addresses=addresses,
        outputs=outputs,
        machine=machine,
        setup=setup,
        case_limit=case_limit,
        compositional=compositional,
    )
    return registration, tuple(
        ptr_producers
    ) if registration.provider is not None else ()
