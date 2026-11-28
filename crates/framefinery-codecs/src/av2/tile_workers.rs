use std::num::NonZeroUsize;

pub(super) fn map_av2_tile_jobs<T: Send>(
    tile_count: usize,
    encode_tile: impl Fn(usize) -> T + Sync,
) -> Vec<T> {
    if tile_count <= 1 {
        return (0..tile_count).map(encode_tile).collect();
    }

    // The current WASM distribution has no way to spawn Rust threads.
    #[cfg(target_family = "wasm")]
    let budget = NonZeroUsize::MIN;
    #[cfg(not(target_family = "wasm"))]
    let budget = std::thread::available_parallelism().unwrap_or(NonZeroUsize::MIN);

    map_with_budget(tile_count, budget, encode_tile)
}

fn map_with_budget<T: Send>(
    tile_count: usize,
    budget: NonZeroUsize,
    encode_tile: impl Fn(usize) -> T + Sync,
) -> Vec<T> {
    let workers = tile_count.min(budget.get());
    if workers <= 1 {
        return (0..tile_count).map(encode_tile).collect();
    }

    // Contiguous ranges keep the output in tile order and surface the first
    // failed tile in that same order, regardless of completion order.
    let tiles_per_worker = tile_count / workers;
    let extra_tiles = tile_count % workers;
    let mut output = Vec::with_capacity(tile_count);
    std::thread::scope(|scope| {
        let encode_tile = &encode_tile;
        let mut handles = Vec::with_capacity(workers);
        for worker in 0..workers {
            let start = worker * tiles_per_worker + worker.min(extra_tiles);
            let len = tiles_per_worker + usize::from(worker < extra_tiles);
            handles.push(
                scope.spawn(move || (start..start + len).map(encode_tile).collect::<Vec<_>>()),
            );
        }
        for handle in handles {
            let tiles = handle
                .join()
                .unwrap_or_else(|panic| std::panic::resume_unwind(panic));
            output.extend(tiles);
        }
    });
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Condvar, Mutex,
    };
    use std::time::Duration;

    #[test]
    fn tile_jobs_use_the_budget_and_keep_input_order() {
        let tile_count = 11;
        for limit in [1, 2, 3, 6, 20] {
            let workers = tile_count.min(limit);
            let waiting = Mutex::new((0, false));
            let wake = Condvar::new();
            let peak = AtomicUsize::new(0);
            let called = Mutex::new(vec![0; tile_count]);
            let result = std::thread::scope(|scope| {
                let jobs = scope.spawn(|| {
                    map_with_budget(tile_count, NonZeroUsize::new(limit).unwrap(), |index| {
                        called.lock().unwrap()[index] += 1;
                        let mut gate = waiting.lock().unwrap();
                        gate.0 += 1;
                        peak.fetch_max(gate.0, Ordering::SeqCst);
                        wake.notify_all();
                        while !gate.1 {
                            gate = wake.wait(gate).unwrap();
                        }
                        gate.0 -= 1;
                        index * 3
                    })
                });
                let gate = waiting.lock().unwrap();
                let (mut gate, _) = wake
                    .wait_timeout_while(gate, Duration::from_secs(5), |gate| gate.0 < workers)
                    .unwrap();
                gate.1 = true;
                wake.notify_all();
                drop(gate);
                jobs.join().unwrap()
            });
            assert_eq!(
                result,
                (0..tile_count).map(|index| index * 3).collect::<Vec<_>>()
            );
            assert_eq!(peak.load(Ordering::SeqCst), workers);
            assert_eq!(called.into_inner().unwrap(), vec![1; tile_count]);
        }
    }

    #[test]
    fn empty_and_single_tile_jobs_run_inline_without_a_worker() {
        let caller = std::thread::current().id();
        let budget = NonZeroUsize::new(8).unwrap();
        assert!(map_with_budget::<()>(0, budget, |_| panic!("unexpected job")).is_empty());
        assert_eq!(
            map_with_budget(1, budget, |_| std::thread::current().id()),
            [caller],
        );
    }

    #[test]
    fn tile_failures_propagate_in_input_order() {
        for limit in [1, 2, 4] {
            let panic = std::panic::catch_unwind(|| {
                map_with_budget(8, NonZeroUsize::new(limit).unwrap(), |index| {
                    if index == 2 || index == 5 {
                        std::panic::panic_any(index);
                    }
                })
            })
            .unwrap_err();
            assert_eq!(panic.downcast_ref::<usize>(), Some(&2));
        }
    }
}
