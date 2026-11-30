#!/bin/sh
# Kernel-only ceiling: how fast can the bridge/VXLAN FDB take remote entries (what zebra does per RT2)?
ns=fdbceil; ip netns del $ns 2>/dev/null; ip netns add $ns
X="ip netns exec $ns"
$X ip link add br0 type bridge; $X ip link add vx0 type vxlan id 1000 local 10.0.0.1 dstport 4789 nolearning
$X ip link set vx0 master br0; $X ip link set br0 up; $X ip link set vx0 up
for N in 4000 16000 64000; do
  $X ip link del vx0; $X ip link add vx0 type vxlan id 1000 local 10.0.0.1 dstport 4789 nolearning; $X ip link set vx0 master br0 up
  python3 -c "
N=$N
with open('/tmp/fdbb','w') as f:
  for i in range(N):
    m='02:%02x:%02x:%02x:%02x:%02x'%(1,(i>>24)&255,(i>>16)&255,(i>>8)&255,i&255)
    f.write('fdb replace %s dev vx0 master static\n'%m)
    f.write('fdb replace %s dev vx0 dst 10.0.0.%d self static\n'%(m,2+i%15))
"
  s=$(date +%s.%N); $X bridge -batch /tmp/fdbb; e=$(date +%s.%N)
  python3 -c "print('kernel FDB: %d MACs (2 entries each) in %.2f s = %.0f MACs/s'%($N,$e-$s,$N/($e-$s)))"
done
ip netns del $ns
