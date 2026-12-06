# frozen_string_literal: true

require "json"
require "open3"
require "ripper"

module DetectRunnerOS
  module_function

  # Read the exact tested tree, without evaluating Ruby from the PR or following
  # symlinks in its checkout.
  def git(*args)
    stdout, status = Open3.capture2("git", *args, binmode: true)
    abort "git #{args.first} failed (#{status.exitstatus})" unless status.success?

    stdout
  end

  def macos_only?(source)
    case Ripper.sexp(source)
    in [:program, [[:class, _, [:var_ref, [:@const, "Formula", _]], [:bodystmt, Array => statements, nil, nil, nil]]]]
      statements.any? do |statement|
        args = case statement
        in [:command, [:@ident, "depends_on", _], args]
          args
        in [:method_add_arg, [:fcall, [:@ident, "depends_on", _]], [:arg_paren, parenthesized_args]]
          parenthesized_args
        else
          next false
        end
        args in [:args_add_block, [[:symbol_literal, [:symbol, [:@ident, "macos", _]]]], false]
      end
    else
      false
    end
  end

  def run(expected_head, output_format, revision)
    # For pull_request, Actions tests a synthetic merge. Its first parent is the
    # base actually used; the second must be the PR head named by the event.
    merge, base, head, extra = git("rev-list", "--parents", "-n", "1", revision, "--").split
    invalid_snapshot = !base || head != expected_head || extra
    abort "Expected a PR merge snapshot with the event head as second parent" if invalid_snapshot

    # Treat renames as delete + add so the destination determines the routing.
    # Deletions by themselves do not need a bottle; casks and syntax run on macOS.
    changes = git("diff", "--no-renames", "--raw", "--no-abbrev", "--diff-filter=AMT", "-z",
                  base, merge, "--", ":(top,glob)Formula/**/*.rb").split("\0")
    formulae = changes.each_slice(2).to_h do |record, path|
      _, mode, _, blob, = record.split
      [path, %w[100644 100755].include?(mode) && macos_only?(git("cat-file", "blob", blob))]
    end
    if output_format == "--json"
      tree = git("rev-parse", "#{merge}^{tree}").strip
      puts JSON.generate({ merge:, base:, head:, tree:, formulae: })
    else
      puts "macos-only=#{formulae.values.all?}"
      has_formulae = !formulae.empty?
      puts "has-formulae=#{has_formulae}" if output_format == "--github-output"
    end
  end
end

DetectRunnerOS.run(ARGV.fetch(0), ARGV[1], ARGV.fetch(2, "HEAD"))
