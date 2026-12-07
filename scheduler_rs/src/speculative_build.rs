// Model building and export run synchronously on the caller thread, before OR-Tools starts.
thread_local! {
    static SPECULATIVE: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

pub(crate) struct SpeculativeBuild {
    previous: bool,
    // The guard must restore the same thread's state.
    _thread: std::marker::PhantomData<std::rc::Rc<()>>,
}

impl SpeculativeBuild {
    pub(crate) fn active() -> bool {
        SPECULATIVE.get()
    }
    pub(crate) fn enter() -> Self {
        Self { previous: SPECULATIVE.replace(true), _thread: std::marker::PhantomData }
    }
}

impl Drop for SpeculativeBuild {
    fn drop(&mut self) {
        SPECULATIVE.set(self.previous);
    }
}
