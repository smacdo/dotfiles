if [ -z "${S_DOTFILE_ROOT+x}" ]; then
  export S_DOTFILE_ROOT="$HOME/.dotfiles"
fi

# Keep PATH entries unique: zsh drops duplicates on every later assignment,
# including ones made by system and per-machine rc files.
typeset -U path PATH

source "${S_DOTFILE_ROOT}/shell_profile/paths.sh"
source "${S_DOTFILE_ROOT}/shell_profile/env.sh"
