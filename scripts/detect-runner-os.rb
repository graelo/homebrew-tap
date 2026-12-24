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

  def macos_only_blob?(mode, blob)
    %w[100644 100755].include?(mode) && macos_only?(git("cat-file", "blob", blob))
  end

  def run(expected_head, output_format, revision)
    # For pull_request, Actions tests a synthetic merge. Its first parent is the
    # base actually used; the second must be the PR head named by the event.
    merge, base, head, extra = git("rev-list", "--parents", "-n", "1", revision, "--").split
    invalid_snapshot = !base || head != expected_head || extra
    abort "Expected a PR merge snapshot with the event head as second parent" if invalid_snapshot

    # Treat renames as delete + add. Deleted recipes still select syntax checks
    # based on their old platform, but only surviving recipes are built/bottled.
    changes = git("diff", "--no-renames", "--raw", "--no-abbrev", "--diff-filter=AMTD", "-z",
                  base, merge, "--", ":(top,glob)Formula/**/*.rb", ":(top,glob)Casks/**/*.rb").split("\0")
    formulae = {}
    deleted_formulae = []
    casks_changed = casks_to_audit = false
    changes.each_slice(2) do |record, path|
      old_mode, mode, old_blob, blob, status = record.split
      if path.start_with?("Casks/")
        casks_changed = true
        casks_to_audit ||= status != "D"
      elsif status == "D"
        next unless output_format == "--github-output"

        deleted_formulae << macos_only_blob?(old_mode.delete_prefix(":"), old_blob)
      else
        formulae[path] = macos_only_blob?(mode, blob)
      end
    end

    case output_format
    when "--json"
      tree = git("rev-parse", "#{merge}^{tree}").strip
      puts JSON.generate({ merge:, base:, head:, tree:, formulae: })
    when "--github-output"
      macos_only = formulae.values.all?
      has_formulae = !formulae.empty?
      runners = []
      if has_formulae || !deleted_formulae.empty? || casks_changed
        runners << { os: "macos-latest", formulae: has_formulae, casks: casks_to_audit }
      end
      unless macos_only && deleted_formulae.all?
        %w[ubuntu-latest ubuntu-26.04-arm].each do |os|
          runners << { os:, formulae: !macos_only, casks: false }
        end
      end
      puts "macos-only=#{macos_only}", "has-formulae=#{has_formulae}", "runners=#{JSON.generate(runners)}"
    else
      puts "macos-only=#{formulae.values.all?}"
    end
  end
end

DetectRunnerOS.run(ARGV.fetch(0), ARGV[1], ARGV.fetch(2, "HEAD"))
