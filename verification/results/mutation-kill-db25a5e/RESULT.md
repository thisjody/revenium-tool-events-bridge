# Mutation kill check on db25a5e (the 5 requeue survivors from the aca39eb run)

One sandbox, mutmut 3.8.1, only these five mutants. The job fails if any survives.

```


revenium_tool_events.store.xǁStoreǁrequeue__mutmut_61: killed
revenium_tool_events.store.xǁStoreǁrequeue__mutmut_73: killed
revenium_tool_events.store.xǁStoreǁrequeue__mutmut_74: killed
revenium_tool_events.store.xǁStoreǁrequeue__mutmut_79: killed
revenium_tool_events.store.xǁStoreǁrequeue__mutmut_81: killed
```

```json
{
 "sha": "db25a5e6710162823a12aaa7d70eb0b62563236e",
 "verdict": "PASS",
 "fails": [],
 "shards": [
  {
   "shard": 0,
   "rc": "0",
   "timeout": false
  }
 ]
}```
